from __future__ import annotations

from app.broker import (
    account_state,
    calc_fees,
    execute_pending_orders,
    get_positions,
    limit_pct,
    save_equity_snapshot,
)
from app.utils import iso_now


def add_order(conn, side, quantity, code="600036.SH", signal_date="2026-12-24", account_id=1):
    cur = conn.execute(
        "INSERT INTO orders(account_id, thscode, side, quantity, status, signal_date, created_at) "
        "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
        (account_id, code, side, int(quantity), signal_date, iso_now()),
    )
    conn.commit()
    return int(cur.lastrowid)


def seed_position(conn, code="600036.SH", shares=100, avg_cost=10.0, account_id=1):
    now = iso_now()
    conn.execute(
        "INSERT INTO positions(account_id, thscode, shares, avg_cost, opened_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(account_id, thscode) DO UPDATE SET "
        "shares = excluded.shares, avg_cost = excluded.avg_cost",
        (account_id, code, shares, avg_cost, now, now),
    )
    conn.commit()


def test_calc_fees_commission_stamp_and_transfer():
    assert calc_fees("buy", 0) == 0.0
    assert calc_fees("buy", 10000) == 5.1  # min commission 5 + transfer 0.1
    assert calc_fees("sell", 10000) == 10.1  # + stamp duty 5
    assert calc_fees("buy", 100000) == 26.0  # 25 + 1
    assert calc_fees("sell", 100000) == 76.0  # 25 + 1 + 50


def test_limit_pct_by_board_and_st():
    assert limit_pct("600036.SH") == 0.10
    assert limit_pct("000333.SZ") == 0.10
    assert limit_pct("300750.SZ") == 0.20
    assert limit_pct("688981.SH") == 0.20
    assert limit_pct("830799.BJ") == 0.30
    assert limit_pct("920001.BJ") == 0.30
    assert limit_pct("600036.SH", "ST测试") == 0.05


def test_buy_order_executes_at_open_with_fees(conn):
    order_id = add_order(conn, "buy", 1000, signal_date="2026-12-24")
    executed = execute_pending_orders(
        conn, 1, "2026-12-25",
        {"600036.SH": {"open": 10.0}},
        {"600036.SH": 10.0},
        {"600036.SH": "招商银行"},
        signal_before="2026-12-25",
    )
    assert len(executed) == 1
    ex = executed[0]
    price = round(10.0 * (1.0 + 0.0005), 2)
    gross = round(price * 1000, 2)
    fee = calc_fees("buy", gross)
    assert ex["order_id"] == order_id
    assert ex["side"] == "buy"
    assert ex["quantity"] == 1000
    assert ex["price"] == price
    assert ex["gross_amount"] == gross
    assert ex["fee"] == fee
    assert ex["trade_date"] == "2026-12-25"

    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    assert order["status"] == "filled"
    assert order["filled_qty"] == 1000
    assert order["filled_price"] == price
    assert order["execute_date"] == "2026-12-25"

    account = conn.execute("SELECT * FROM accounts WHERE id = 1").fetchone()
    assert account["cash"] == round(200000.0 - (gross + fee), 2)
    pos = conn.execute("SELECT * FROM positions WHERE account_id = 1 AND thscode = '600036.SH'").fetchone()
    assert pos["shares"] == 1000
    assert pos["avg_cost"] == round((gross + fee) / 1000, 6)

    trade = conn.execute("SELECT * FROM trades WHERE order_id = ?", (order_id,)).fetchone()
    assert trade["side"] == "buy"
    assert trade["quantity"] == 1000
    assert trade["net_amount"] == -round(gross + fee, 2)
    assert trade["avg_cost_after"] == pos["avg_cost"]
    ledger = conn.execute("SELECT * FROM cash_ledger").fetchall()
    assert len(ledger) == 1
    assert ledger[0]["kind"] == "trade_buy"
    assert ledger[0]["amount"] == -round(gross + fee, 2)


def test_t_plus_one_guard_blocks_same_day_order(conn):
    order_id = add_order(conn, "buy", 500, signal_date="2026-12-25")
    args = (
        conn, 1, "2026-12-25",
        {"600036.SH": {"open": 10.0}}, {"600036.SH": 10.0}, {"600036.SH": "招商银行"},
    )
    assert execute_pending_orders(*args, signal_before="2026-12-25") == []
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    assert order["status"] == "pending"
    assert conn.execute("SELECT COUNT(*) AS n FROM positions").fetchone()["n"] == 0

    # the same order becomes eligible on the next trading day
    executed = execute_pending_orders(
        conn, 1, "2026-12-28",
        {"600036.SH": {"open": 10.0}}, {"600036.SH": 10.0}, {"600036.SH": "招商银行"},
        signal_before="2026-12-28",
    )
    assert len(executed) == 1 and executed[0]["quantity"] == 500


def test_limit_up_open_blocks_buy(conn):
    order_id = add_order(conn, "buy", 100, signal_date="2026-12-24")
    executed = execute_pending_orders(
        conn, 1, "2026-12-25",
        {"600036.SH": {"open": 11.0}}, {"600036.SH": 10.0}, {"600036.SH": "招商银行"},
        signal_before="2026-12-25",
    )
    assert executed == []
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    assert order["status"] == "rejected"
    assert "涨停" in order["reject_reason"]
    assert conn.execute("SELECT cash FROM accounts WHERE id = 1").fetchone()["cash"] == 200000.0


def test_limit_down_open_blocks_sell(conn):
    seed_position(conn, shares=100, avg_cost=10.0)
    order_id = add_order(conn, "sell", 100, signal_date="2026-12-24")
    executed = execute_pending_orders(
        conn, 1, "2026-12-25",
        {"600036.SH": {"open": 9.0}}, {"600036.SH": 10.0}, {"600036.SH": "招商银行"},
        signal_before="2026-12-25",
    )
    assert executed == []
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    assert order["status"] == "rejected"
    assert "跌停" in order["reject_reason"]
    assert get_positions(conn, 1)[0]["shares"] == 100


def test_sell_executes_and_realizes_pnl(conn):
    conn.execute("UPDATE accounts SET cash = 190000.0 WHERE id = 1")
    conn.commit()
    seed_position(conn, shares=1000, avg_cost=10.0)
    order_id = add_order(conn, "sell", 1000, signal_date="2026-12-25")
    executed = execute_pending_orders(
        conn, 1, "2026-12-28",
        {"600036.SH": {"open": 11.0}}, {"600036.SH": 10.0}, {"600036.SH": "招商银行"},
        signal_before="2026-12-28",
    )
    assert len(executed) == 1
    price = round(11.0 * (1.0 - 0.0005), 2)
    gross = round(price * 1000, 2)
    fee = calc_fees("sell", gross)
    net = round(gross - fee, 2)
    ex = executed[0]
    assert ex["price"] == price
    assert ex["fee"] == fee
    assert ex["realized_pnl"] == round(net - 10.0 * 1000, 2)
    assert conn.execute("SELECT cash FROM accounts WHERE id = 1").fetchone()["cash"] == round(190000.0 + net, 2)
    assert get_positions(conn, 1) == []
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    assert order["status"] == "filled"
    assert order["filled_qty"] == 1000
    ledger = conn.execute("SELECT * FROM cash_ledger").fetchone()
    assert ledger["kind"] == "trade_sell"
    assert ledger["amount"] == net


def test_odd_lot_position_can_be_closed_in_full(conn):
    seed_position(conn, shares=150, avg_cost=10.0)
    add_order(conn, "sell", 150, signal_date="2026-12-24")
    executed = execute_pending_orders(
        conn, 1, "2026-12-25",
        {"600036.SH": {"open": 10.0}}, {"600036.SH": 10.0}, {"600036.SH": "招商银行"},
        signal_before="2026-12-25",
    )
    assert len(executed) == 1 and executed[0]["quantity"] == 150
    assert get_positions(conn, 1) == []


def test_insufficient_cash_rejects_buy(conn):
    conn.execute("UPDATE accounts SET cash = 500.0 WHERE id = 1")
    conn.commit()
    order_id = add_order(conn, "buy", 100, signal_date="2026-12-24")
    executed = execute_pending_orders(
        conn, 1, "2026-12-25",
        {"600036.SH": {"open": 10.0}}, {"600036.SH": 10.0}, {"600036.SH": "招商银行"},
        signal_before="2026-12-25",
    )
    assert executed == []
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    assert order["status"] == "rejected"
    assert "可用现金不足" in order["reject_reason"]
    assert conn.execute("SELECT cash FROM accounts WHERE id = 1").fetchone()["cash"] == 500.0


def test_missing_bar_rejects_order(conn):
    order_id = add_order(conn, "buy", 100, signal_date="2026-12-24")
    executed = execute_pending_orders(
        conn, 1, "2026-12-25", {}, {}, {}, signal_before="2026-12-25"
    )
    assert executed == []
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    assert order["status"] == "rejected"
    assert "当日无行情" in order["reject_reason"]


def test_account_state_marks_to_market_and_tracks_drawdown(conn):
    conn.execute("UPDATE accounts SET cash = 190000.0 WHERE id = 1")
    conn.commit()
    seed_position(conn, shares=1000, avg_cost=10.0)
    state = account_state(conn, 1, {"600036.SH": 10.0})
    assert state["cash"] == 190000.0
    assert state["market_value"] == 10000.0
    assert state["total_equity"] == 200000.0
    assert state["nav"] == 1.0
    assert state["peak_equity"] == 200000.0
    assert state["drawdown"] == 0.0
    p = state["positions"][0]
    assert p["pnl"] == 0.0 and p["weight"] == 0.05
    save_equity_snapshot(conn, 1, "2026-12-25", state)
    snap = conn.execute("SELECT * FROM equity_snapshots WHERE trade_date = '2026-12-25'").fetchone()
    assert snap["total_equity"] == 200000.0 and snap["nav"] == 1.0

    later = account_state(conn, 1, {"600036.SH": 8.5})
    assert later["market_value"] == 8500.0
    assert later["total_equity"] == 198500.0
    assert later["peak_equity"] == 200000.0
    assert later["drawdown"] == round((200000.0 - 198500.0) / 200000.0, 6)
    assert later["positions"][0]["pnl"] == -1500.0
    assert later["nav"] == round(198500.0 / 200000.0, 6)
