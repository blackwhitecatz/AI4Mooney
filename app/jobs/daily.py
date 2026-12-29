"""Daily post-close job (runs at ~15:10 on trading days).

Sequence for signal date D:
  1. fetch/refresh 3y daily bars for the 1-5 watchlist stocks (Hithink Financial API)
  2. if no bar for D exists yet -> skipped (weekend / holiday / data not ready)
  3. score T-suitability and store scores
  4. execute orders created on earlier days at D's open (paper broker)
  5. save mark-to-market equity snapshot and peak/drawdown
  6. rule-based stop-loss / take-profit exits (source="risk")
  7. for each remaining watchlist stock ask DeepSeek for a JSON decision at D's close
  8. deterministic risk clamps/rejects it and creates pending orders for D+1 open
  9. record a `runs` row so the web UI can show status
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime
from typing import Any, Callable

from app.broker import account_state, execute_pending_orders, get_positions, save_equity_snapshot
from app.config import DEFAULT_RUN_TIME, EARLIEST_DAILY_RUN_TIME, Settings
from app.data.hithink import HithinkClient, history_window
from app.db import get_account, get_active_stocks, get_risk_settings, get_setting, prune_old_data
from app.risk import RiskParams, forced_exit_reason, validate_decision
from app.scoring.tscore import ScoringError, score_bars
from app.services import save_bars, save_score
from app.strategy.deepseek import DeepSeekAdvisor, StrategyError
from app.utils import CST, iso_now, now_cst

log = logging.getLogger("ai4mooney.jobs")


class DailyJobError(RuntimeError):
    """Raised when the daily job cannot complete."""


def _finish_run(conn: Any, run_date: str, status: str, message: str) -> None:
    conn.execute(
        "UPDATE runs SET status = ?, finished_at = ?, message = ? WHERE run_date = ? AND kind = 'daily'",
        (status, iso_now(), message[:1000], run_date),
    )
    conn.commit()


def _record_order(
    conn: Any, account_id: int, code: str, side: str, quantity: int, signal_date: str, decision_id: int
) -> int:
    cur = conn.execute(
        "INSERT INTO orders(account_id, thscode, side, quantity, status, decision_id, signal_date, created_at) "
        "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
        (account_id, code, side, int(quantity), decision_id, signal_date, iso_now()),
    )
    return int(cur.lastrowid)


def _build_position_payload(pos_row: Any, price: float, total_equity: float) -> dict[str, Any] | None:
    if pos_row is None or int(pos_row["shares"]) <= 0:
        return None
    shares = int(pos_row["shares"])
    avg = float(pos_row["avg_cost"])
    return {
        "shares": shares,
        "avg_cost": round(avg, 4),
        "pnl_pct": round(price / avg - 1.0, 4) if avg > 0 else 0.0,
        "weight": round(shares * price / total_equity, 4) if total_equity > 0 else 0.0,
    }


def _time_gate_message(conn: Any, settings: Settings, target_day: date, now: datetime) -> str | None:
    """Block same-day runs before the close is final (Beijing time)."""
    if target_day != now.date():
        return None
    configured = str(get_setting(conn, "run_time", settings.run_time or DEFAULT_RUN_TIME) or DEFAULT_RUN_TIME)
    earliest = max(configured, EARLIEST_DAILY_RUN_TIME)
    now_hhmm = now.strftime("%H:%M")
    if now_hhmm < earliest:
        return (
            f"未到运行时间：当日任务最早可在北京时间 {earliest} 运行（当前 {now_hhmm}，北京时间）；"
            "盘中行情未收盘，不生成决策。"
        )
    return None


def _rollback_ai_decisions(conn: Any, decision_ids: list[int]) -> None:
    """Remove AI decisions (and their still-pending orders) from a failed AI phase."""
    if not decision_ids:
        return
    try:
        for decision_id in decision_ids:
            orders = conn.execute(
                "SELECT id, status FROM orders WHERE decision_id = ?", (decision_id,)
            ).fetchall()
            if any(o["status"] != "pending" for o in orders):
                log.warning("skip rollback of decision %s: order already processed", decision_id)
                continue
            for order in orders:
                conn.execute("DELETE FROM orders WHERE id = ?", (order["id"],))
            conn.execute(
                "DELETE FROM decisions WHERE id = ? AND source = 'ai'", (decision_id,)
            )
        conn.commit()
    except Exception:
        conn.rollback()
        log.exception("failed to roll back partial AI decisions")


def run_daily_job(
    conn: Any,
    settings: Settings,
    trade_date: str | None = None,
    force: bool = False,
    fetch_news: bool = True,
    advisor_factory: Callable[[], Any] | None = None,
    hithink_factory: Callable[[], Any] | None = None,
    sleep_seconds: float = 0.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or now_cst()
    if now.tzinfo is None:
        now = now.replace(tzinfo=CST)
    else:
        now = now.astimezone(CST)
    today = now.date()
    target = trade_date or today.isoformat()
    try:
        target_day = date.fromisoformat(target)
    except ValueError as exc:
        raise DailyJobError("日期格式应为 YYYY-MM-DD") from exc

    existing = conn.execute(
        "SELECT * FROM runs WHERE run_date = ? AND kind = 'daily'", (target,)
    ).fetchone()
    if existing is not None and existing["status"] == "success" and not force:
        return {
            "status": "skipped",
            "run_date": target,
            "message": "该日每日任务已成功完成；如需重跑请使用强制运行",
        }
    gate_message = _time_gate_message(conn, settings, target_day, now)
    if gate_message is not None:
        return {"status": "skipped", "run_date": target, "message": gate_message}
    if existing is None:
        conn.execute(
            "INSERT INTO runs(run_date, kind, status, started_at) VALUES (?, 'daily', 'running', ?)",
            (target, iso_now()),
        )
    else:
        conn.execute(
            "UPDATE runs SET status = 'running', started_at = ?, finished_at = NULL, message = NULL "
            "WHERE id = ?",
            (iso_now(), existing["id"]),
        )
    conn.commit()

    hithink: Any = None
    advisor: Any = None

    try:
        stocks = [dict(s) for s in get_active_stocks(conn)]
        if not stocks:
            raise DailyJobError("观察池为空：请先在网页中加入 1-5 只观察股")
        account = get_account(conn)
        if account is None:
            raise DailyJobError("账户尚未初始化")
        account_id = int(account["id"])
        params = RiskParams.from_dict(get_risk_settings(conn))

        if hithink_factory is not None:
            hithink = hithink_factory()
        else:
            if not settings.hithink_api_key:
                raise DailyJobError("未配置 HITHINK_FINANCE_API_KEY，无法获取行情")
            hithink = HithinkClient(settings.hithink_api_key, base_url=settings.hithink_base_url)

        codes = [s["thscode"] for s in stocks]
        end_day = max(today, target_day)
        start, end = history_window(end_day, years=3)
        try:
            bars_map = hithink.historical_batch(codes, start, end)
        except Exception as exc:
            raise DailyJobError(f"获取历史行情失败：{exc}") from exc

        for code in codes:
            save_bars(conn, code, bars_map.get(code) or [])
        conn.commit()

        bars_by_code: dict[str, list[dict[str, Any]]] = {}
        for code in codes:
            raw_bars = [b for b in (bars_map.get(code) or []) if b.get("trade_date", "") <= target]
            raw_bars.sort(key=lambda b: b["trade_date"])
            bars_by_code[code] = raw_bars

        if not any(bars and bars[-1]["trade_date"] == target for bars in bars_by_code.values()):
            latest_dates = [bars[-1]["trade_date"] for bars in bars_by_code.values() if bars]
            latest = max(latest_dates) if latest_dates else "无"
            message = f"非交易日或今日行情尚未更新（最新行情日期：{latest}），未做决策"
            _finish_run(conn, target, "skipped", message)
            return {"status": "skipped", "run_date": target, "message": message}

        # refresh T-suitability scores with the latest data
        for code, bars in bars_by_code.items():
            if bars:
                try:
                    save_score(conn, code, score_bars(bars))
                except ScoringError as exc:
                    log.info("score skipped for %s: %s", code, exc)
        conn.commit()

        bars_today = {
            code: bars[-1]
            for code, bars in bars_by_code.items()
            if bars and bars[-1]["trade_date"] == target
        }
        prev_closes: dict[str, float] = {}
        for code, bars in bars_by_code.items():
            if bars and bars[-1]["trade_date"] == target and len(bars) >= 2:
                prev_closes[code] = float(bars[-2]["close"])
        names = {s["thscode"]: s["name"] for s in stocks}

        # 1) execute yesterday's (or older) pending orders at today's open
        executed = execute_pending_orders(
            conn, account_id, target, bars_today, prev_closes, names, signal_before=target
        )

        prices = {
            code: float(bars[-1]["close"]) for code, bars in bars_by_code.items() if bars
        }
        state = account_state(conn, account_id, prices)
        save_equity_snapshot(conn, account_id, target, state)

        forced_exits: list[str] = []
        orders_created = 0

        # 2) deterministic stop-loss / take-profit exits
        for pos in get_positions(conn, account_id):
            code = pos["thscode"]
            bar = bars_today.get(code)
            if bar is None:
                continue
            already = conn.execute(
                "SELECT 1 FROM decisions WHERE thscode = ? AND signal_date = ?", (code, target)
            ).fetchone()
            if already is not None:
                continue
            price = float(bar["close"])
            shares = int(pos["shares"])
            reason = forced_exit_reason(float(pos["avg_cost"]), price, shares, params)
            if not reason:
                continue
            risk_off = state["drawdown"] >= params.max_drawdown_pct
            checked = validate_decision(
                "sell", shares, price, shares, state["cash"], state["total_equity"], risk_off, params
            )
            stock_name = names.get(code) or code
            input_summary = {
                "date": target,
                "stock": {"thscode": code, "name": stock_name},
                "price_data": {"close": price, "avg_cost": round(float(pos["avg_cost"]), 4)},
                "rule": {"stop_loss_pct": params.stop_loss_pct, "take_profit_pct": params.take_profit_pct},
            }
            cur = conn.execute(
                "INSERT INTO decisions(account_id, thscode, stock_name, signal_date, action, quantity, reason, "
                "confidence, invalidation, model, source, prompt_version, input_json, raw_response, status, "
                "risk_note, created_at) VALUES (?, ?, ?, ?, 'sell', ?, ?, 1.0, '', 'rule-based', 'risk', 'rule-v1', "
                "?, NULL, 'recorded', '', ?)",
                (
                    account_id, code, stock_name, target, checked.get("quantity", shares) if checked["allowed"] else shares,
                    reason, json.dumps(input_summary, ensure_ascii=False), iso_now(),
                ),
            )
            decision_id = int(cur.lastrowid)
            if checked["allowed"]:
                order_id = _record_order(conn, account_id, code, "sell", checked["quantity"], target, decision_id)
                conn.execute(
                    "UPDATE decisions SET status = 'order_created', risk_note = ?, order_id = ? WHERE id = ?",
                    (checked.get("note") or "", order_id, decision_id),
                )
                orders_created += 1
            else:
                conn.execute(
                    "UPDATE decisions SET status = 'rejected_by_risk', risk_note = ? WHERE id = ?",
                    (checked.get("note", ""), decision_id),
                )
            conn.commit()
            forced_exits.append(code)

        # 3) AI decisions
        if advisor_factory is None:
            def advisor_factory() -> Any:  # type: ignore[no-redef]
                return DeepSeekAdvisor(
                    settings.deepseek_api_key,
                    model=settings.deepseek_model,
                    base_url=settings.deepseek_base_url,
                )

        ai_decisions = 0
        action_counts = {"buy": 0, "sell": 0, "hold": 0}
        new_ai_decision_ids: list[int] = []

        try:
            for stock in stocks:
                code = stock["thscode"]
                bar = bars_today.get(code)
                if bar is None:
                    continue  # suspended / no bar today -> no decision
                already = conn.execute(
                    "SELECT 1 FROM decisions WHERE thscode = ? AND signal_date = ?", (code, target)
                ).fetchone()
                if already is not None:
                    continue
                bars = bars_by_code[code]
                price = float(bar["close"])
                state = account_state(conn, account_id, prices)
                risk_off = state["drawdown"] >= params.max_drawdown_pct
                pos_row = conn.execute(
                    "SELECT * FROM positions WHERE account_id = ? AND thscode = ? AND shares > 0",
                    (account_id, code),
                ).fetchone()
                held = int(pos_row["shares"]) if pos_row is not None else 0
                position_payload = _build_position_payload(pos_row, price, state["total_equity"])

                news: list[dict[str, Any]] = []
                if fetch_news:
                    try:
                        news = hithink.stock_news(code, 5) or []
                    except Exception as exc:
                        log.warning("news fetch failed for %s: %s", code, exc)
                        news = []

                if advisor is None:
                    advisor = advisor_factory()
                    if advisor is None:
                        raise DailyJobError("AI 策略未配置")
                stock_payload = {"thscode": code, "name": stock["name"], "sector": stock["sector"]}
                state_payload = {**state, "risk_off": risk_off}
                try:
                    decision = advisor.decide(
                        stock_payload, bars[-260:], position_payload, state_payload, params.as_dict(), news
                    )
                except StrategyError as exc:
                    raise DailyJobError(f"AI 决策失败（{code}）：{exc}") from exc
                except Exception as exc:
                    raise DailyJobError(f"AI 决策失败（{code}）：{exc}") from exc

                action = decision["action"]
                quantity = int(decision["quantity"])
                action_counts[action] = action_counts.get(action, 0) + 1
                ai_decisions += 1
                cur = conn.execute(
                    "INSERT INTO decisions(account_id, thscode, stock_name, signal_date, action, quantity, reason, "
                    "confidence, invalidation, model, source, prompt_version, input_json, raw_response, status, "
                    "risk_note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ai', ?, ?, ?, 'recorded', '', ?)",
                    (
                        account_id,
                        code,
                        stock["name"],
                        target,
                        action,
                        quantity,
                        decision.get("reason", ""),
                        decision.get("confidence", 0.0),
                        decision.get("invalidation", ""),
                        decision.get("model", settings.deepseek_model),
                        decision.get("prompt_version", ""),
                        json.dumps(decision.get("input_summary"), ensure_ascii=False, default=str),
                        decision.get("raw_response"),
                        iso_now(),
                    ),
                )
                decision_id = int(cur.lastrowid)
                new_ai_decision_ids.append(decision_id)

                if action in ("buy", "sell"):
                    checked = validate_decision(
                        action, quantity, price, held, state["cash"], state["total_equity"], risk_off, params
                    )
                    if checked["allowed"]:
                        order_id = _record_order(
                            conn, account_id, code, action, checked["quantity"], target, decision_id
                        )
                        conn.execute(
                            "UPDATE decisions SET status = 'order_created', risk_note = ?, order_id = ? WHERE id = ?",
                            (checked.get("note") or "", order_id, decision_id),
                        )
                        orders_created += 1
                    else:
                        conn.execute(
                            "UPDATE decisions SET status = 'rejected_by_risk', risk_note = ? WHERE id = ?",
                            (checked.get("note", ""), decision_id),
                        )
                conn.commit()

                if sleep_seconds > 0:
                    time.sleep(sleep_seconds)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            _rollback_ai_decisions(conn, new_ai_decision_ids)
            raise

        summary = {
            "run_date": target,
            "executed_orders": executed,
            "forced_exits": forced_exits,
            "ai_decisions": ai_decisions,
            "action_counts": action_counts,
            "orders_created": orders_created,
            "status": "success",
        }
        message = (
            f"AI 决策 {ai_decisions} 条（买 {action_counts['buy']} / 卖 {action_counts['sell']} / "
            f"持有 {action_counts['hold']}）；新订单 {orders_created} 笔；开盘成交 {len(executed)} 笔"
            + (f"；风控强制清仓 {len(forced_exits)} 只" if forced_exits else "")
        )
        _finish_run(conn, target, "success", json.dumps(summary, ensure_ascii=False))
        prune_old_data(conn, keep_days=90)
        conn.commit()
        return {"status": "success", "run_date": target, "message": message, "summary": summary}

    except DailyJobError as exc:
        _finish_run(conn, target, "failed", str(exc))
        raise
    except Exception as exc:
        log.exception("daily job failed")
        message = f"每日任务异常：{exc}"
        _finish_run(conn, target, "failed", message)
        raise DailyJobError(message) from exc
    finally:
        if advisor is not None:
            try:
                advisor.close()
            except Exception:
                pass
        if hithink is not None:
            try:
                hithink.close()
            except Exception:
                pass
