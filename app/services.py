"""Application services: scoring cache, watchlist, search, dashboard & export."""
from __future__ import annotations

import json
import logging
import re
from contextlib import closing
from typing import Any, Iterable

from app import __version__
from app.broker import account_state, get_positions
from app.data.hithink import HithinkClient, HithinkError, history_window
from app.db import (
    DEFAULT_WATCHLIST,
    MAX_WATCHLIST,
    MIN_WATCHLIST,
    SECTOR_CANDIDATES,
    get_account,
    get_active_stocks,
    get_risk_settings,
    rows_to_dicts,
)
from app.scoring.tscore import ScoringError, score_bars, score_grade
from app.utils import iso_now, safe_json_loads, today_cst

log = logging.getLogger("ai4mooney.services")


class ServiceError(Exception):
    """User-facing business error."""


# ---------------------------------------------------------------------------
# Stock code helpers
# ---------------------------------------------------------------------------
def normalize_thscode(raw: Any) -> str:
    code = str(raw or "").strip().upper()
    if "." in code:
        base, suffix = code.split(".", 1)
        if re.fullmatch(r"\d{6}", base) and suffix in ("SH", "SZ", "BJ"):
            return f"{base}.{suffix}"
        raise ServiceError("股票代码格式无效，应为 6 位数字（如 600036 或 600036.SH）")
    if re.fullmatch(r"\d{6}", code):
        if code.startswith("92") or code.startswith(("8", "4")):
            return code + ".BJ"
        if code.startswith(("6", "9")):
            return code + ".SH"
        return code + ".SZ"
    raise ServiceError("股票代码格式无效，应为 6 位数字（如 600036 或 600036.SH）")


def _ticker(thscode: str) -> str:
    return thscode.split(".")[0]


# ---------------------------------------------------------------------------
# Bars & scores persistence
# ---------------------------------------------------------------------------
BAR_COLUMNS = ("open", "high", "low", "close", "volume", "turnover")


def save_bars(conn: Any, thscode: str, bars: Iterable[dict[str, Any]]) -> int:
    rows: list[tuple[Any, ...]] = []
    for b in bars:
        try:
            trade_date = str(b.get("trade_date") or "")
            open_, high, low, close = (float(b[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError):
            continue
        if not trade_date or close <= 0 or low <= 0 or high <= 0 or open_ <= 0:
            continue
        rows.append(
            (
                thscode,
                trade_date,
                open_,
                high,
                low,
                close,
                float(b.get("volume") or 0.0),
                float(b.get("turnover") or 0.0),
            )
        )
    if not rows:
        return 0
    conn.executemany(
        "INSERT INTO bars(thscode, trade_date, open, high, low, close, volume, turnover) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(thscode, trade_date) DO UPDATE SET open = excluded.open, high = excluded.high, "
        "low = excluded.low, close = excluded.close, volume = excluded.volume, turnover = excluded.turnover",
        rows,
    )
    return len(rows)


def save_score(conn: Any, thscode: str, result: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO scores(thscode, asof_date, total, components_json, metrics_json, computed_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(thscode, asof_date) DO UPDATE SET total = excluded.total, "
        "components_json = excluded.components_json, metrics_json = excluded.metrics_json, "
        "computed_at = excluded.computed_at",
        (
            thscode,
            result["asof_date"],
            float(result["total"]),
            json.dumps(result["components"], ensure_ascii=False),
            json.dumps(result["metrics"], ensure_ascii=False),
            iso_now(),
        ),
    )


def latest_score_rows(conn: Any, thscode: str | None = None) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT s.* FROM scores s JOIN ("
        "  SELECT thscode, MAX(asof_date) AS md FROM scores GROUP BY thscode"
        ") m ON s.thscode = m.thscode AND s.asof_date = m.md"
    ).fetchall()
    return {r["thscode"]: r for r in rows}


def score_to_view(row: Any | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "total": round(float(row["total"]), 4),
        "grade": score_grade(float(row["total"])),
        "components": safe_json_loads(row["components_json"]) or [],
        "metrics": safe_json_loads(row["metrics_json"]) or {},
        "asof_date": row["asof_date"],
        "computed_at": row["computed_at"],
    }


def get_score_view(conn: Any, thscode: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM scores WHERE thscode = ? ORDER BY asof_date DESC LIMIT 1", (thscode,)
    ).fetchone()
    return score_to_view(row)


def latest_closes(conn: Any, codes: Iterable[str]) -> dict[str, float]:
    prices: dict[str, float] = {}
    for code in codes:
        row = conn.execute(
            "SELECT close FROM bars WHERE thscode = ? ORDER BY trade_date DESC LIMIT 1", (code,)
        ).fetchone()
        if row:
            prices[code] = float(row["close"])
    return prices


def recent_closes(conn: Any, thscode: str, n: int = 2) -> list[float]:
    rows = conn.execute(
        "SELECT close FROM bars WHERE thscode = ? ORDER BY trade_date DESC LIMIT ?", (thscode, n)
    ).fetchall()
    return [float(r["close"]) for r in reversed(rows)]


# ---------------------------------------------------------------------------
# Onboarding / candidates / watchlist / search
# ---------------------------------------------------------------------------
def sector_overview() -> list[dict[str, Any]]:
    order: list[str] = []
    counts: dict[str, int] = {}
    defaults: dict[str, int] = {}
    for _thscode, _name, sector, is_default, _order in SECTOR_CANDIDATES:
        if sector not in counts:
            order.append(sector)
            counts[sector] = 0
            defaults[sector] = 0
        counts[sector] += 1
        if is_default:
            defaults[sector] += 1
    return [{"name": s, "count": counts[s], "default_count": defaults[s]} for s in order]


def _stock_meta(conn: Any) -> dict[str, dict[str, str]]:
    meta = {
        r["thscode"]: {"name": r["name"], "sector": r["sector"]}
        for r in conn.execute("SELECT thscode, name, sector FROM sector_candidates").fetchall()
    }
    for r in conn.execute("SELECT thscode, name, sector FROM stocks").fetchall():
        meta[r["thscode"]] = {"name": r["name"], "sector": r["sector"]}
    return meta


def get_candidates(conn: Any, sectors: list[str] | None = None) -> list[dict[str, Any]]:
    wanted = set(sectors or [])
    rows = conn.execute("SELECT * FROM sector_candidates ORDER BY sort_order").fetchall()
    score_rows = latest_score_rows(conn)
    sector_order: dict[str, int] = {}
    for _thscode, _name, sector, _is_default, _order in SECTOR_CANDIDATES:
        sector_order.setdefault(sector, len(sector_order))
    result: list[dict[str, Any]] = []
    for r in rows:
        if wanted and r["sector"] not in wanted:
            continue
        result.append(
            {
                "thscode": r["thscode"],
                "ticker": _ticker(r["thscode"]),
                "name": r["name"],
                "sector": r["sector"],
                "is_default": bool(r["is_default"]),
                "score": score_to_view(score_rows.get(r["thscode"])),
            }
        )
    result.sort(
        key=lambda c: (
            sector_order.get(c["sector"], 99),
            0 if c["score"] else 1,
            -(c["score"]["total"] if c["score"] else 0.0),
            c["ticker"],
        )
    )
    return result


def get_watchlist(conn: Any) -> list[dict[str, Any]]:
    stocks = [dict(r) for r in get_active_stocks(conn)]
    price_map = latest_closes(conn, [s["thscode"] for s in stocks])
    score_rows = latest_score_rows(conn)
    held: dict[str, Any] = {}
    account = get_account(conn)
    if account:
        for p in get_positions(conn, account["id"]):
            held[p["thscode"]] = dict(p)
    result: list[dict[str, Any]] = []
    for s in stocks:
        code = s["thscode"]
        closes = recent_closes(conn, code, 2)
        change = round(closes[-1] / closes[-2] - 1, 5) if len(closes) == 2 and closes[-2] else None
        pos = held.get(code)
        result.append(
            {
                "thscode": code,
                "ticker": _ticker(code),
                "name": s["name"],
                "sector": s["sector"],
                "added_at": s["added_at"],
                "price": price_map.get(code),
                "change_pct": change,
                "score": score_to_view(score_rows.get(code)),
                "holding": (
                    {
                        "shares": int(pos["shares"]),
                        "avg_cost": round(float(pos["avg_cost"]), 4),
                    }
                    if pos
                    else None
                ),
            }
        )
    return result


def onboarding_data(conn: Any) -> dict[str, Any]:
    watchlist = get_watchlist(conn)
    return {
        "has_watchlist": len(watchlist) > 0,
        "watchlist": watchlist,
        "sectors": sector_overview(),
        "max_watchlist": MAX_WATCHLIST,
        "min_watchlist": MIN_WATCHLIST,
        "default_watchlist": [
            {"thscode": thscode, "name": name, "sector": sector}
            for thscode, name, sector, is_default, _order in SECTOR_CANDIDATES
            if is_default
        ],
    }


def add_to_watchlist(conn: Any, thscode: Any, client: HithinkClient | None = None) -> dict[str, Any]:
    code = normalize_thscode(thscode)
    active = get_active_stocks(conn)
    if any(s["thscode"] == code for s in active):
        raise ServiceError(f"{code} 已在观察池中")
    if len(active) >= MAX_WATCHLIST:
        raise ServiceError(f"观察池最多 {MAX_WATCHLIST} 只股票，请先移除一只再添加")

    existing = conn.execute("SELECT * FROM stocks WHERE thscode = ?", (code,)).fetchone()
    if existing is not None:
        conn.execute(
            "UPDATE stocks SET active = 1, added_at = ? WHERE thscode = ?", (iso_now(), code)
        )
    else:
        cand = conn.execute(
            "SELECT name, sector FROM sector_candidates WHERE thscode = ?", (code,)
        ).fetchone()
        if cand is not None:
            name, sector = cand["name"], cand["sector"]
        else:
            if client is None:
                raise ServiceError("未配置数据源，无法校验该股票")
            try:
                snaps = client.snapshot([code])
            except HithinkError as exc:
                raise ServiceError(f"查询股票信息失败：{exc}") from exc
            if not snaps:
                raise ServiceError(f"未找到股票 {code}，请检查代码")
            name = str(snaps[0].get("name") or code)
            sector = "其他"
        conn.execute(
            "INSERT INTO stocks(thscode, ticker, name, sector, active, added_at) VALUES (?, ?, ?, ?, 1, ?)",
            (code, _ticker(code), name, sector, iso_now()),
        )
    conn.commit()
    for item in get_watchlist(conn):
        if item["thscode"] == code:
            return item
    raise ServiceError("添加观察股失败")


def remove_from_watchlist(conn: Any, thscode: Any) -> None:
    code = normalize_thscode(thscode)
    active = get_active_stocks(conn)
    if not any(s["thscode"] == code for s in active):
        raise ServiceError(f"{code} 不在观察池中")
    if len(active) <= MIN_WATCHLIST:
        raise ServiceError(f"观察池至少保留 {MIN_WATCHLIST} 只股票")
    account = get_account(conn)
    if account is not None:
        pos = conn.execute(
            "SELECT 1 FROM positions WHERE account_id = ? AND thscode = ? AND shares > 0",
            (account["id"], code),
        ).fetchone()
        if pos is not None:
            raise ServiceError(f"{code} 仍有持仓，卖出清仓后才能移出观察池")
    pending = conn.execute(
        "SELECT 1 FROM orders WHERE thscode = ? AND status = 'pending' LIMIT 1", (code,)
    ).fetchone()
    if pending is not None:
        raise ServiceError(f"{code} 还有待执行订单，订单处理后才能移出观察池")
    conn.execute("UPDATE stocks SET active = 0 WHERE thscode = ?", (code,))
    conn.commit()


def search_stocks(conn: Any, query: str, client: HithinkClient | None = None) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    q_upper = q.upper()
    like = f"%{q}%"
    meta = _stock_meta(conn)
    results: dict[str, dict[str, Any]] = {}

    local = conn.execute(
        "SELECT thscode, name FROM sector_candidates WHERE name LIKE ? OR thscode LIKE ? OR substr(thscode,1,6) LIKE ? "
        "LIMIT 10",
        (f"%{q}%", f"%{q_upper}%", f"%{q}%"),
    ).fetchall()
    for r in local:
        code = r["thscode"]
        info = meta.get(code, {})
        results[code] = {
            "thscode": code, "ticker": _ticker(code), "name": r["name"], "sector": info.get("sector", "其他"),
            "source": "本地候选池",
        }

    if client is not None and len(q) >= 2:
        try:
            remote = client.search(q, limit=10)
        except HithinkError as exc:
            log.warning("remote search failed: %s", exc)
            remote = []
        for item in remote:
            raw_code = item.get("thscode") or item.get("code")
            if not raw_code:
                continue
            try:
                code = normalize_thscode(raw_code)
            except ServiceError:
                continue
            if code in results:
                continue
            info = meta.get(code, {})
            results[code] = {
                "thscode": code,
                "ticker": _ticker(code),
                "name": str(item.get("name") or info.get("name") or code),
                "sector": info.get("sector", "其他"),
                "source": "Hithink",
            }
    return list(results.values())[:15]


def score_candidates(
    conn: Any, client: HithinkClient, sectors: list[str] | None = None, force: bool = False
) -> dict[str, Any]:
    today = today_cst()
    candidates = get_candidates(conn, sectors=sectors)
    if not candidates:
        raise ServiceError("未找到候选股票")
    to_fetch: list[str] = []
    for c in candidates:
        if not force and c["score"] and str(c["score"].get("computed_at", ""))[:10] == today.isoformat():
            continue
        to_fetch.append(c["thscode"])

    failed: list[str] = []
    if to_fetch:
        try:
            start, end = history_window(today, years=3)
            bars_map = client.historical_batch(to_fetch, start, end)
        except HithinkError as exc:
            raise ServiceError(f"获取历史行情失败：{exc}") from exc
        for code in to_fetch:
            bars = bars_map.get(code) or []
            if not bars:
                failed.append(code)
                continue
            save_bars(conn, code, bars)
            try:
                result = score_bars(bars)
            except ScoringError as exc:
                log.warning("score %s failed: %s", code, exc)
                failed.append(code)
                continue
            save_score(conn, code, result)
        conn.commit()
    return {"candidates": get_candidates(conn, sectors=sectors), "fetched": len(to_fetch), "failed": failed}


# ---------------------------------------------------------------------------
# Dashboard / export
# ---------------------------------------------------------------------------
def _decision_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    return d


def dashboard_data(conn: Any) -> dict[str, Any]:
    account = get_account(conn)
    if account is None:
        raise ServiceError("账户尚未初始化")
    stocks = get_active_stocks(conn)
    held = get_positions(conn, account["id"])
    codes = [s["thscode"] for s in stocks] + [p["thscode"] for p in held]
    prices = latest_closes(conn, codes)
    state = account_state(conn, account["id"], prices)
    risk = get_risk_settings(conn)
    score_rows = latest_score_rows(conn)
    meta = _stock_meta(conn)
    holdings = {p["thscode"]: p for p in state["positions"]}

    latest_decisions = conn.execute(
        "SELECT d.* FROM decisions d JOIN (SELECT thscode, MAX(id) mid FROM decisions GROUP BY thscode) m "
        "ON d.id = m.mid"
    ).fetchall()
    decision_by_code = {d["thscode"]: _decision_dict(d) for d in latest_decisions}

    watchlist: list[dict[str, Any]] = []
    for s in stocks:
        code = s["thscode"]
        closes = recent_closes(conn, code, 2)
        change = round(closes[-1] / closes[-2] - 1, 5) if len(closes) == 2 and closes[-2] else None
        watchlist.append(
            {
                "thscode": code,
                "ticker": _ticker(code),
                "name": s["name"],
                "sector": s["sector"],
                "price": prices.get(code),
                "change_pct": change,
                "score": score_to_view(score_rows.get(code)),
                "position": holdings.get(code),
                "latest_decision": decision_by_code.get(code),
            }
        )

    pending_orders = rows_to_dicts(
        conn.execute("SELECT * FROM orders WHERE status = 'pending' ORDER BY id").fetchall()
    )
    for o in pending_orders:
        o["name"] = meta.get(o["thscode"], {}).get("name") or o["thscode"]

    recent_trades = rows_to_dicts(
        conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 20").fetchall()
    )
    for t in recent_trades:
        t["name"] = meta.get(t["thscode"], {}).get("name") or t["thscode"]

    recent_decisions = rows_to_dicts(
        conn.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT 30").fetchall()
    )
    for d in recent_decisions:
        d["name"] = meta.get(d["thscode"], {}).get("name") or d.get("stock_name") or d["thscode"]

    latest_run_row = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    latest_run = dict(latest_run_row) if latest_run_row else None

    return {
        "account": {k: state[k] for k in (
            "cash", "initial_capital", "market_value", "total_equity", "nav", "peak_equity", "drawdown"
        )},
        "risk": risk,
        "risk_off": state["drawdown"] >= risk["max_drawdown_pct"],
        "watchlist": watchlist,
        "pending_orders": pending_orders,
        "recent_trades": recent_trades,
        "recent_decisions": recent_decisions,
        "latest_run": latest_run,
        "equity": rows_to_dicts(
            conn.execute(
                "SELECT trade_date, total_equity, nav, drawdown FROM equity_snapshots ORDER BY trade_date"
            ).fetchall()
        ),
    }


def export_bundle(conn: Any) -> dict[str, Any]:
    data = dashboard_data(conn)
    account = get_account(conn)
    decisions = rows_to_dicts(conn.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT 60").fetchall())
    return {
        "meta": {
            "app": "AI4Mooney",
            "version": __version__,
            "exported_at": iso_now(),
            "disclaimer": "虚拟盘实验记录，不构成任何投资建议。",
        },
        "account": data["account"],
        "risk": data["risk"],
        "watchlist": data["watchlist"],
        "equity": data["equity"],
        "decisions": decisions,
        "orders": data["pending_orders"],
        "trades": rows_to_dicts(
            conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 200").fetchall()
        ),
    }
