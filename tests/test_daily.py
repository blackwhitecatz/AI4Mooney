from __future__ import annotations

from datetime import datetime

import pytest

from app.db import set_setting
from app.jobs.daily import DailyJobError, run_daily_job
from app.services import add_to_watchlist
from app.strategy.deepseek import StrategyError
from app.utils import CST
from tests.helpers import FakeAdvisor, FakeHithink, bars_until, series_bars

CODES = ["600036.SH", "000333.SZ"]
NOW = datetime(2026, 12, 29, 15, 30, tzinfo=CST)


def total_series():
    return series_bars(
        start="2026-01-05",
        end="2026-12-31",
        overrides={
            "2026-12-25": {"open": 10.20},
            "2026-12-28": {"open": 9.50, "high": 9.60, "low": 8.40, "close": 8.50},
            "2026-12-29": {"open": 8.40, "high": 8.60, "low": 8.20, "close": 8.50},
        },
    )


def make_hithink(series, end):
    return FakeHithink({code: bars_until(series, end) for code in CODES})


def test_daily_full_cycle_buy_execute_stop_loss_and_sell(conn, settings):
    for code in CODES:
        add_to_watchlist(conn, code)
    series = total_series()

    # ---------------- day 1: AI proposes a buy, pending for next open ----------------
    day1 = "2026-12-24"
    hk1 = make_hithink(series, day1)
    adv1 = FakeAdvisor({"600036.SH": {"action": "buy", "quantity": 500}})
    r1 = run_daily_job(
        conn, settings, trade_date=day1, fetch_news=True,
        advisor_factory=lambda: adv1, hithink_factory=lambda: hk1, now=NOW,
    )
    assert r1["status"] == "success"
    s1 = r1["summary"]
    assert s1["executed_orders"] == []
    assert s1["forced_exits"] == []
    assert s1["ai_decisions"] == 2
    assert s1["action_counts"] == {"buy": 1, "sell": 0, "hold": 1}
    assert s1["orders_created"] == 1
    assert hk1.closed and adv1.closed
    assert sorted(hk1.news_calls) == sorted(CODES)
    assert sorted(adv1.calls) == sorted(CODES)
    assert "AI 决策 2 条" in r1["message"]

    decision = conn.execute(
        "SELECT * FROM decisions WHERE thscode = '600036.SH' AND signal_date = ?", (day1,)
    ).fetchone()
    assert decision["action"] == "buy" and decision["quantity"] == 500
    assert decision["source"] == "ai" and decision["status"] == "order_created"
    assert decision["order_id"] is not None
    assert decision["model"] == "fake-model" and decision["prompt_version"] == "test"
    assert decision["raw_response"] == "{}"
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (decision["order_id"],)).fetchone()
    assert order["status"] == "pending" and order["side"] == "buy"
    assert order["quantity"] == 500 and order["signal_date"] == day1
    run_row = conn.execute(
        "SELECT * FROM runs WHERE run_date = ? AND kind = 'daily'", (day1,)
    ).fetchone()
    assert run_row["status"] == "success" and run_row["finished_at"]
    # both stocks got a score today
    assert conn.execute("SELECT COUNT(*) AS n FROM scores WHERE asof_date = ?", (day1,)).fetchone()["n"] == 2

    # a second run on the same day is a no-op unless forced
    again = run_daily_job(conn, settings, trade_date=day1, now=NOW)
    assert again["status"] == "skipped" and "成功完成" in again["message"]
    assert conn.execute("SELECT COUNT(*) AS n FROM decisions").fetchone()["n"] == 2

    # ---------------- day 2: pending buy fills at the open ----------------
    day2 = "2026-12-25"
    hk2 = make_hithink(series, day2)
    adv2 = FakeAdvisor()
    r2 = run_daily_job(
        conn, settings, trade_date=day2, fetch_news=False,
        advisor_factory=lambda: adv2, hithink_factory=lambda: hk2, now=NOW,
    )
    assert r2["status"] == "success"
    s2 = r2["summary"]
    assert len(s2["executed_orders"]) == 1
    ex = s2["executed_orders"][0]
    assert ex["thscode"] == "600036.SH" and ex["side"] == "buy" and ex["quantity"] == 500
    assert ex["price"] == round(10.20 * (1.0 + 0.0005), 2)
    assert s2["orders_created"] == 0
    assert hk2.news_calls == []  # fetch_news=False
    pos = conn.execute("SELECT * FROM positions WHERE account_id = 1 AND thscode = '600036.SH'").fetchone()
    assert pos["shares"] == 500
    order = conn.execute(
        "SELECT * FROM orders WHERE thscode = '600036.SH' AND side = 'buy'"
    ).fetchone()
    assert order["status"] == "filled" and order["execute_date"] == day2
    assert conn.execute("SELECT COUNT(*) AS n FROM trades").fetchone()["n"] == 1
    snap = conn.execute("SELECT * FROM equity_snapshots WHERE trade_date = ?", (day2,)).fetchone()
    assert snap is not None and snap["total_equity"] > 0

    # ---------------- day 3: close drops >10% -> rule-based stop-loss sell order ----------------
    day3 = "2026-12-28"
    hk3 = make_hithink(series, day3)
    adv3 = FakeAdvisor()
    r3 = run_daily_job(
        conn, settings, trade_date=day3, fetch_news=False,
        advisor_factory=lambda: adv3, hithink_factory=lambda: hk3, now=NOW,
    )
    assert r3["status"] == "success"
    s3 = r3["summary"]
    assert s3["executed_orders"] == []
    assert s3["forced_exits"] == ["600036.SH"]
    assert s3["ai_decisions"] == 1
    assert s3["action_counts"] == {"buy": 0, "sell": 0, "hold": 1}
    assert s3["orders_created"] == 1
    assert adv3.calls == ["000333.SZ"]
    risk_dec = conn.execute(
        "SELECT * FROM decisions WHERE thscode = '600036.SH' AND signal_date = ?", (day3,)
    ).fetchone()
    assert risk_dec["source"] == "risk" and risk_dec["action"] == "sell"
    assert risk_dec["quantity"] == 500 and risk_dec["status"] == "order_created"
    assert "风控止损" in risk_dec["reason"]
    sell_order = conn.execute("SELECT * FROM orders WHERE id = ?", (risk_dec["order_id"],)).fetchone()
    assert sell_order["side"] == "sell" and sell_order["quantity"] == 500
    assert sell_order["status"] == "pending" and sell_order["signal_date"] == day3

    # ---------------- day 4: stop-loss sell fills at the open ----------------
    day4 = "2026-12-29"
    hk4 = make_hithink(series, day4)
    adv4 = FakeAdvisor()
    r4 = run_daily_job(
        conn, settings, trade_date=day4, fetch_news=False,
        advisor_factory=lambda: adv4, hithink_factory=lambda: hk4, now=NOW,
    )
    assert r4["status"] == "success"
    s4 = r4["summary"]
    assert len(s4["executed_orders"]) == 1
    sell = s4["executed_orders"][0]
    assert sell["thscode"] == "600036.SH" and sell["side"] == "sell" and sell["quantity"] == 500
    assert sell["realized_pnl"] < 0
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM positions WHERE account_id = 1 AND thscode = '600036.SH'"
    ).fetchone()["n"] == 0
    trades = conn.execute("SELECT * FROM trades ORDER BY id").fetchall()
    assert [t["side"] for t in trades] == ["buy", "sell"]
    assert s4["ai_decisions"] == 2
    assert conn.execute("SELECT COUNT(*) AS n FROM runs WHERE status = 'success'").fetchone()["n"] == 4


def test_daily_skips_when_no_bar_for_target_date(conn, settings):
    add_to_watchlist(conn, "600036.SH")
    series = series_bars(start="2026-01-05", end="2026-12-31")
    hk = FakeHithink({"600036.SH": bars_until(series, "2026-12-25")})
    adv = FakeAdvisor()
    target = "2026-12-26"  # Saturday
    result = run_daily_job(
        conn, settings, trade_date=target,
        advisor_factory=lambda: adv, hithink_factory=lambda: hk, now=NOW,
    )
    assert result["status"] == "skipped"
    assert "非交易日" in result["message"]
    assert adv.calls == [] and hk.news_calls == []
    assert not adv.closed and hk.closed
    row = conn.execute("SELECT * FROM runs WHERE run_date = ?", (target,)).fetchone()
    assert row["status"] == "skipped" and row["message"] == result["message"]
    assert conn.execute("SELECT COUNT(*) AS n FROM decisions").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM equity_snapshots").fetchone()["n"] == 0


def test_daily_without_hithink_key_fails_cleanly(conn, settings):
    assert settings.hithink_api_key == ""
    add_to_watchlist(conn, "600036.SH")
    target = "2026-12-25"
    with pytest.raises(DailyJobError, match="HITHINK_FINANCE_API_KEY"):
        run_daily_job(conn, settings, trade_date=target, now=NOW)
    row = conn.execute("SELECT * FROM runs WHERE run_date = ?", (target,)).fetchone()
    assert row["status"] == "failed"
    assert "HITHINK_FINANCE_API_KEY" in row["message"]
    assert conn.execute("SELECT COUNT(*) AS n FROM decisions").fetchone()["n"] == 0


def test_daily_ai_failure_marks_run_failed_and_closes_clients(conn, settings):
    add_to_watchlist(conn, "600036.SH")
    series = series_bars(start="2026-01-05", end="2026-12-31")
    target = "2026-12-25"
    hk = FakeHithink({"600036.SH": bars_until(series, target)})
    adv = FakeAdvisor(fail=True)
    with pytest.raises(DailyJobError, match="模拟 AI 故障"):
        run_daily_job(
            conn, settings, trade_date=target,
            advisor_factory=lambda: adv, hithink_factory=lambda: hk, now=NOW,
        )
    row = conn.execute("SELECT * FROM runs WHERE run_date = ?", (target,)).fetchone()
    assert row["status"] == "failed"
    assert adv.closed and hk.closed
    assert conn.execute("SELECT COUNT(*) AS n FROM decisions").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0


def test_daily_empty_watchlist_fails(conn, settings):
    target = "2026-12-25"
    with pytest.raises(DailyJobError, match="观察池为空"):
        run_daily_job(conn, settings, trade_date=target, now=NOW)
    row = conn.execute("SELECT * FROM runs WHERE run_date = ?", (target,)).fetchone()
    assert row["status"] == "failed"


def test_daily_blocks_intraday_same_day_run(conn, settings):
    add_to_watchlist(conn, "600036.SH")
    series = series_bars(start="2026-01-05", end="2026-12-31")
    target = "2026-12-29"
    hk = FakeHithink({"600036.SH": bars_until(series, target)})
    adv = FakeAdvisor()
    early = datetime(2026, 12, 29, 14, 39, tzinfo=CST)
    result = run_daily_job(
        conn, settings, trade_date=target, now=early,
        advisor_factory=lambda: adv, hithink_factory=lambda: hk,
    )
    assert result["status"] == "skipped"
    assert "未到运行时间" in result["message"]
    assert "15:10" in result["message"] and "14:39" in result["message"]
    assert hk.history_calls == [] and adv.calls == []
    assert conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM decisions").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0


def test_daily_time_gate_honors_configured_time(conn, settings):
    add_to_watchlist(conn, "600036.SH")
    set_setting(conn, "run_time", "16:00")
    conn.commit()
    series = series_bars(start="2026-01-05", end="2026-12-31")
    target = "2026-12-25"
    hk = FakeHithink({"600036.SH": bars_until(series, target)})
    adv = FakeAdvisor()
    early = datetime(2026, 12, 25, 15, 30, tzinfo=CST)
    result = run_daily_job(
        conn, settings, trade_date=target, now=early,
        advisor_factory=lambda: adv, hithink_factory=lambda: hk,
    )
    assert result["status"] == "skipped"
    assert "16:00" in result["message"] and "15:30" in result["message"]
    assert hk.history_calls == [] and adv.calls == []
    assert conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"] == 0


def test_daily_time_gate_enforces_earliest_when_configured_earlier(conn, settings):
    add_to_watchlist(conn, "600036.SH")
    set_setting(conn, "run_time", "09:00")
    conn.commit()
    series = series_bars(start="2026-01-05", end="2026-12-31")
    target = "2026-12-25"
    hk = FakeHithink({"600036.SH": bars_until(series, target)})
    adv = FakeAdvisor()
    blocked = run_daily_job(
        conn, settings, trade_date=target,
        now=datetime(2026, 12, 25, 14, 59, tzinfo=CST),
        advisor_factory=lambda: adv, hithink_factory=lambda: hk,
    )
    assert blocked["status"] == "skipped" and "15:10" in blocked["message"]
    assert hk.history_calls == [] and adv.calls == []
    assert conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"] == 0
    later = datetime(2026, 12, 25, 15, 10, tzinfo=CST)
    allowed = run_daily_job(
        conn, settings, trade_date=target, now=later,
        advisor_factory=lambda: adv, hithink_factory=lambda: hk,
    )
    assert allowed["status"] == "success"


class FailOnSecondAdvisor(FakeAdvisor):
    def decide(self, stock, bars, position, state, params, news=None):
        if stock["thscode"] == "600036.SH":
            self.calls.append(stock["thscode"])
            raise StrategyError("模拟第二只 AI 故障")
        return super().decide(stock, bars, position, state, params, news)


def test_daily_partial_ai_failure_rolls_back_ai_decisions_and_orders(conn, settings):
    add_to_watchlist(conn, "000333.SZ")
    add_to_watchlist(conn, "600036.SH")
    series = series_bars(start="2026-01-05", end="2026-12-31")
    target = "2026-12-25"
    hk = FakeHithink({"000333.SZ": bars_until(series, target), "600036.SH": bars_until(series, target)})
    adv = FailOnSecondAdvisor({"000333.SZ": {"action": "buy", "quantity": 500}})
    with pytest.raises(DailyJobError, match="模拟第二只 AI 故障"):
        run_daily_job(
            conn, settings, trade_date=target, fetch_news=False, now=NOW,
            advisor_factory=lambda: adv, hithink_factory=lambda: hk,
        )
    assert adv.calls == ["000333.SZ", "600036.SH"]
    assert adv.closed and hk.closed
    row = conn.execute("SELECT * FROM runs WHERE run_date = ?", (target,)).fetchone()
    assert row["status"] == "failed"
    assert conn.execute("SELECT COUNT(*) AS n FROM decisions WHERE source = 'ai'").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0
