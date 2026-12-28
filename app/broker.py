"""Paper-trading broker: next-open execution, A-share fees, T+1 friendly ledger.

Rules implemented:
  * buy/sell orders created after close are executed at the NEXT trading day's open
    (with slippage), so a position bought today can never be sold the same day (T+1).
  * 100-share board lots for buys; odd lots only when closing a whole position.
  * limit-up open blocks buys, limit-down open blocks sells (approximate by board).
  * commission (0.025%, min 5 CNY), transfer fee (0.001%), stamp duty (0.05%, sell only).
  * every cash movement is written to an append-only cash_ledger.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any

from app.utils import iso_now

log = logging.getLogger("ai4mooney.broker")

LOT = 100
COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
STAMP_DUTY_RATE = 0.0005
TRANSFER_FEE_RATE = 0.00001
SLIPPAGE = 0.0005
PRICE_TOLERANCE = 0.01


# ---------------------------------------------------------------------------
# Pure pricing helpers (also unit-tested directly)
# ---------------------------------------------------------------------------
def calc_fees(side: str, gross: float) -> float:
    if gross <= 0:
        return 0.0
    commission = max(MIN_COMMISSION, gross * COMMISSION_RATE)
    transfer = gross * TRANSFER_FEE_RATE
    stamp = gross * STAMP_DUTY_RATE if side == "sell" else 0.0
    return round(commission + transfer + stamp, 2)


def limit_pct(thscode: str, name: str | None = None) -> float:
    code = thscode.split(".")[0]
    if name and "ST" in name.upper():
        return 0.05
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def _reject(conn: sqlite3.Connection, order_id: int, trade_date: str, reason: str) -> None:
    conn.execute(
        "UPDATE orders SET status = 'rejected', execute_date = ?, processed_at = ?, reject_reason = ? "
        "WHERE id = ? AND status = 'pending'",
        (trade_date, iso_now(), reason, order_id),
    )
    conn.commit()


def _execute_order(
    conn: sqlite3.Connection,
    account_id: int,
    order: sqlite3.Row,
    trade_date: str,
    bars_by_code: dict[str, dict[str, Any]],
    prev_close_by_code: dict[str, float],
    names: dict[str, str],
) -> dict[str, Any] | None:
    order_id = int(order["id"])
    code = order["thscode"]
    side = order["side"]
    bar = bars_by_code.get(code)
    if not bar or not bar.get("open"):
        _reject(conn, order_id, trade_date, "当日无行情（停牌或数据缺失），未成交")
        return None

    open_price = float(bar["open"])
    if open_price <= 0:
        _reject(conn, order_id, trade_date, "开盘价无效，未成交")
        return None

    prev_close = prev_close_by_code.get(code)
    name = names.get(code, code)
    if prev_close and prev_close > 0:
        pct = limit_pct(code, name)
        limit_up = round(prev_close * (1.0 + pct), 2)
        limit_down = round(prev_close * (1.0 - pct), 2)
        if side == "buy" and open_price >= limit_up - PRICE_TOLERANCE:
            _reject(conn, order_id, trade_date, f"开盘涨停（{open_price:.2f} ≥ {limit_up:.2f}），买入未成交")
            return None
        if side == "sell" and open_price <= limit_down + PRICE_TOLERANCE:
            _reject(conn, order_id, trade_date, f"开盘跌停（{open_price:.2f} ≤ {limit_down:.2f}），卖出未成交")
            return None

    account = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if account is None:
        raise RuntimeError("account not found")
    pos = conn.execute(
        "SELECT * FROM positions WHERE account_id = ? AND thscode = ?", (account_id, code)
    ).fetchone()

    if side == "buy":
        price = round(open_price * (1.0 + SLIPPAGE), 2)
        qty = max(0, int(order["quantity"]) // LOT * LOT)
        # reduce lots if cash (incl. fees) is insufficient
        while qty > 0:
            gross_try = round(price * qty, 2)
            if gross_try + calc_fees("buy", gross_try) <= float(account["cash"]) + 1e-6:
                break
            qty -= LOT
        if qty <= 0:
            _reject(conn, order_id, trade_date, "可用现金不足以买入 1 手，未成交")
            return None
    else:
        price = round(open_price * (1.0 - SLIPPAGE), 2)
        held = int(pos["shares"]) if pos else 0
        qty = min(int(order["quantity"]), held)
        if qty <= 0:
            _reject(conn, order_id, trade_date, "无可卖持仓，未成交")
            return None

    gross = round(price * qty, 2)
    fee = calc_fees(side, gross)
    now = iso_now()

    try:
        if side == "buy":
            net = round(gross + fee, 2)
            old_shares = int(pos["shares"]) if pos else 0
            old_avg = float(pos["avg_cost"]) if pos else 0.0
            new_shares = old_shares + qty
            new_avg = round((old_shares * old_avg + gross + fee) / new_shares, 6)
            cash_after = round(float(account["cash"]) - net, 2)
            realized = 0.0

            conn.execute("UPDATE accounts SET cash = ?, updated_at = ? WHERE id = ?", (cash_after, now, account_id))
            conn.execute(
                "INSERT INTO positions(account_id, thscode, shares, avg_cost, opened_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(account_id, thscode) DO UPDATE SET shares = excluded.shares, "
                "avg_cost = excluded.avg_cost, updated_at = excluded.updated_at",
                (account_id, code, new_shares, new_avg, now, now),
            )
            cash_delta = -net
            kind = "trade_buy"
            avg_after = new_avg
        else:
            old_shares = int(pos["shares"])
            old_avg = float(pos["avg_cost"])
            new_shares = old_shares - qty
            net = round(gross - fee, 2)
            cash_after = round(float(account["cash"]) + net, 2)
            realized = round((gross - fee) - old_avg * qty, 2)
            avg_after = old_avg if new_shares > 0 else 0.0

            conn.execute("UPDATE accounts SET cash = ?, updated_at = ? WHERE id = ?", (cash_after, now, account_id))
            if new_shares > 0:
                conn.execute(
                    "UPDATE positions SET shares = ?, updated_at = ? WHERE account_id = ? AND thscode = ?",
                    (new_shares, now, account_id, code),
                )
            else:
                conn.execute(
                    "DELETE FROM positions WHERE account_id = ? AND thscode = ?", (account_id, code)
                )
            cash_delta = net
            kind = "trade_sell"

        conn.execute(
            "UPDATE orders SET status = 'filled', execute_date = ?, processed_at = ?, filled_qty = ?, "
            "filled_price = ?, fee = ? WHERE id = ?",
            (trade_date, now, qty, price, fee, order_id),
        )
        cur = conn.execute(
            "INSERT INTO trades(order_id, account_id, thscode, side, trade_date, quantity, price, "
            "gross_amount, fee, net_amount, avg_cost_after, realized_pnl, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (order_id, account_id, code, side, trade_date, qty, price, gross, fee,
             cash_delta, avg_after, realized, now),
        )
        trade_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO cash_ledger(account_id, trade_date, amount, kind, ref_type, ref_id, memo, created_at) "
            "VALUES (?, ?, ?, ?, 'trade', ?, ?, ?)",
            (account_id, trade_date, cash_delta, kind, trade_id, f"{code} {side} {qty}股 @ {price:.2f}", now),
        )
        # safety check: cash must never go negative
        sanity = conn.execute("SELECT cash FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if float(sanity["cash"]) < -0.01:
            raise RuntimeError("cash would become negative")
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "order_id": order_id,
        "trade_id": trade_id,
        "thscode": code,
        "side": side,
        "quantity": qty,
        "price": price,
        "gross_amount": gross,
        "fee": fee,
        "realized_pnl": realized,
        "trade_date": trade_date,
    }


def execute_pending_orders(
    conn: sqlite3.Connection,
    account_id: int,
    trade_date: str,
    bars_by_code: dict[str, dict[str, Any]],
    prev_close_by_code: dict[str, float],
    names: dict[str, str],
    signal_before: str | None = None,
) -> list[dict[str, Any]]:
    """Execute pending orders (from earlier signals) at `trade_date` open.

    `signal_before` guards against same-day execution (T+1): when set, only
    orders whose signal_date is strictly earlier than this date are eligible.
    """
    sql = "SELECT * FROM orders WHERE account_id = ? AND status = 'pending'"
    args: list[Any] = [account_id]
    if signal_before is not None:
        sql += " AND signal_date < ?"
        args.append(signal_before)
    sql += " ORDER BY id"
    rows = conn.execute(sql, args).fetchall()
    executed: list[dict[str, Any]] = []
    for order in rows:
        result = _execute_order(conn, account_id, order, trade_date, bars_by_code, prev_close_by_code, names)
        if result:
            executed.append(result)
    return executed


# ---------------------------------------------------------------------------
# Mark-to-market & snapshots
# ---------------------------------------------------------------------------
def get_positions(conn: sqlite3.Connection, account_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM positions WHERE account_id = ? AND shares > 0 ORDER BY thscode", (account_id,)
    ).fetchall()


def account_state(conn: sqlite3.Connection, account_id: int, prices: dict[str, float]) -> dict[str, Any]:
    account = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    positions = get_positions(conn, account_id)
    cash = float(account["cash"])
    initial = float(account["initial_capital"])
    details: list[dict[str, Any]] = []
    market_value = 0.0
    for pos in positions:
        code = pos["thscode"]
        price = float(prices.get(code, pos["avg_cost"]))
        shares = int(pos["shares"])
        value = round(shares * price, 2)
        market_value += value
        details.append(
            {
                "thscode": code,
                "shares": shares,
                "avg_cost": round(float(pos["avg_cost"]), 4),
                "price": price,
                "market_value": value,
                "pnl": round((price - float(pos["avg_cost"])) * shares, 2),
                "pnl_pct": round(price / float(pos["avg_cost"]) - 1.0, 4) if pos["avg_cost"] else 0.0,
            }
        )
    market_value = round(market_value, 2)
    equity = round(cash + market_value, 2)
    last = conn.execute(
        "SELECT peak_equity FROM equity_snapshots WHERE account_id = ? ORDER BY trade_date DESC LIMIT 1",
        (account_id,),
    ).fetchone()
    previous_peak = float(last["peak_equity"]) if last else initial
    peak = max(previous_peak, equity, initial)
    drawdown = max(0.0, (peak - equity) / peak) if peak > 0 else 0.0
    for d in details:
        d["weight"] = round(d["market_value"] / equity, 4) if equity > 0 else 0.0
    return {
        "account_id": account_id,
        "cash": round(cash, 2),
        "initial_capital": initial,
        "market_value": market_value,
        "total_equity": equity,
        "nav": round(equity / initial, 6) if initial else 1.0,
        "peak_equity": round(peak, 2),
        "drawdown": round(drawdown, 6),
        "positions": details,
    }


def save_equity_snapshot(conn: sqlite3.Connection, account_id: int, trade_date: str, state: dict[str, Any]) -> None:
    import json

    conn.execute(
        "INSERT INTO equity_snapshots(account_id, trade_date, cash, market_value, total_equity, nav, "
        "peak_equity, drawdown, positions_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(account_id, trade_date) DO UPDATE SET cash = excluded.cash, "
        "market_value = excluded.market_value, total_equity = excluded.total_equity, nav = excluded.nav, "
        "peak_equity = excluded.peak_equity, drawdown = excluded.drawdown, "
        "positions_json = excluded.positions_json, created_at = excluded.created_at",
        (
            account_id,
            trade_date,
            state["cash"],
            state["market_value"],
            state["total_equity"],
            state["nav"],
            state["peak_equity"],
            state["drawdown"],
            json.dumps(state["positions"], ensure_ascii=False),
            iso_now(),
        ),
    )
    conn.commit()
