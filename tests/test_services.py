from __future__ import annotations

import pytest

from app.db import (
    DEFAULT_RISK_SETTINGS,
    DEFAULT_WATCHLIST,
    MAX_WATCHLIST,
    SECTOR_CANDIDATES,
    get_account,
    get_risk_settings,
    get_setting,
    save_risk_settings,
)
from app.services import (
    ServiceError,
    add_to_watchlist,
    dashboard_data,
    export_bundle,
    get_candidates,
    get_watchlist,
    normalize_thscode,
    onboarding_data,
    remove_from_watchlist,
    save_bars,
    save_score,
    score_candidates,
    search_stocks,
    sector_overview,
)
from app.scoring.tscore import score_bars
from app.utils import iso_now, today_cst
from tests.helpers import FakeHithink, make_bars


def test_init_db_seeds_defaults(conn):
    account = get_account(conn)
    assert account["name"] == "AI4Mooney 虚拟盘"
    assert account["initial_capital"] == 200000.0
    assert account["cash"] == 200000.0
    assert get_setting(conn, "run_time") == "15:10"
    assert get_risk_settings(conn) == DEFAULT_RISK_SETTINGS
    assert conn.execute("SELECT COUNT(*) AS n FROM sector_candidates").fetchone()["n"] == len(SECTOR_CANDIDATES)
    assert len(DEFAULT_WATCHLIST) == MAX_WATCHLIST == 5
    save_risk_settings(conn, {"max_position_pct": 0.5, "unknown_key": 1.0})
    risk = get_risk_settings(conn)
    assert risk["max_position_pct"] == 0.5
    assert "unknown_key" not in risk
    # initialisation is idempotent and never resets the account
    assert conn.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()["n"] == 1


def test_normalize_thscode():
    assert normalize_thscode("600036") == "600036.SH"
    assert normalize_thscode("900901") == "900901.SH"
    assert normalize_thscode("000333") == "000333.SZ"
    assert normalize_thscode("300750") == "300750.SZ"
    assert normalize_thscode("430047") == "430047.BJ"
    assert normalize_thscode("830799") == "830799.BJ"
    assert normalize_thscode("920001") == "920001.BJ"
    assert normalize_thscode("600036.sh") == "600036.SH"
    assert normalize_thscode(" 000001 ") == "000001.SZ"
    for bad in ("", "12345", "600036.XX", "abcdef", "600036.SH.X"):
        with pytest.raises(ServiceError):
            normalize_thscode(bad)


def test_sector_overview_and_candidates(conn):
    sectors = sector_overview()
    assert [s["name"] for s in sectors] == [
        "银行", "家电", "能源资源", "保险券商", "食品饮料", "科技制造", "公用事业", "医药"
    ]
    assert sum(s["count"] for s in sectors) == len(SECTOR_CANDIDATES)
    all_candidates = get_candidates(conn)
    assert len(all_candidates) == len(SECTOR_CANDIDATES)
    banks = get_candidates(conn, ["银行"])
    assert len(banks) == 3
    assert all(c["sector"] == "银行" for c in banks)
    assert all(c["score"] is None for c in banks)
    banks_and_appliances = get_candidates(conn, ["银行", "家电"])
    assert {c["sector"] for c in banks_and_appliances} == {"银行", "家电"}
    assert len(banks_and_appliances) == 6
    ob = onboarding_data(conn)
    assert ob["has_watchlist"] is False
    assert ob["max_watchlist"] == 5 and ob["min_watchlist"] == 1
    assert len(ob["default_watchlist"]) == 5
    assert {d["thscode"] for d in ob["default_watchlist"]} == set(DEFAULT_WATCHLIST)
    assert {"thscode", "name", "sector"} <= set(ob["default_watchlist"][0])


def test_watchlist_add_remove_and_limits(conn):
    item = add_to_watchlist(conn, "600036")
    assert item["thscode"] == "600036.SH" and item["name"] == "招商银行" and item["holding"] is None
    assert len(get_watchlist(conn)) == 1
    with pytest.raises(ServiceError, match="已在观察池"):
        add_to_watchlist(conn, "600036.SH")
    with pytest.raises(ServiceError, match="至少保留"):
        remove_from_watchlist(conn, "600036")

    for code in ("000333", "601088", "601318", "601899"):
        add_to_watchlist(conn, code)
    assert len(get_watchlist(conn)) == 5
    with pytest.raises(ServiceError, match="最多 5 只"):
        add_to_watchlist(conn, "600519")

    remove_from_watchlist(conn, "601899")
    assert len(get_watchlist(conn)) == 4

    now = iso_now()
    conn.execute(
        "INSERT INTO positions(account_id, thscode, shares, avg_cost, opened_at, updated_at) VALUES (1, '600036.SH', 100, 10.0, ?, ?)",
        (now, now),
    )
    conn.commit()
    with pytest.raises(ServiceError, match="仍有持仓"):
        remove_from_watchlist(conn, "600036.SH")
    conn.execute("DELETE FROM positions WHERE thscode = '600036.SH'")
    conn.execute(
        "INSERT INTO orders(account_id, thscode, side, quantity, status, signal_date, created_at) "
        "VALUES (1, '600036.SH', 'buy', 100, 'pending', '2026-12-25', ?)",
        (now,),
    )
    conn.commit()
    with pytest.raises(ServiceError, match="待执行订单"):
        remove_from_watchlist(conn, "600036.SH")
    conn.execute("DELETE FROM orders")
    conn.commit()
    remove_from_watchlist(conn, "600036.SH")
    assert len(get_watchlist(conn)) == 3
    with pytest.raises(ServiceError, match="不在观察池"):
        remove_from_watchlist(conn, "600036.SH")


def test_add_unknown_code_requires_client(conn):
    with pytest.raises(ServiceError, match="未配置数据源"):
        add_to_watchlist(conn, "600000")
    client = FakeHithink({})
    item = add_to_watchlist(conn, "600000", client)
    assert item["thscode"] == "600000.SH"
    assert item["name"] == "测试股600000"
    assert item["sector"] == "其他"


def test_search_stocks_local_and_remote(conn):
    assert search_stocks(conn, "", None) == []
    assert search_stocks(conn, "   ", None) == []
    results = search_stocks(conn, "招商", None)
    assert len(results) == 1
    assert results[0]["thscode"] == "600036.SH"
    assert results[0]["source"] == "本地候选池"
    assert results[0]["name"] == "招商银行"

    client = FakeHithink({})
    client.search = lambda query, limit=10: [
        {"thscode": "600036.SH", "name": "重复项"},
        {"thscode": "600000", "name": "浦发银行"},
    ]
    results = search_stocks(conn, "招商", client)
    assert len(results) == 2
    by_code = {r["thscode"]: r for r in results}
    assert by_code["600036.SH"]["source"] == "本地候选池"
    assert by_code["600000.SH"]["source"] == "Hithink"
    assert by_code["600000.SH"]["name"] == "浦发银行"


def test_score_candidates_caches_for_today_and_force_refreshes(conn):
    end = today_cst().isoformat()
    bars = make_bars(260, end=end)
    bank_codes = ["600036.SH", "601398.SH", "601288.SH"]
    client = FakeHithink({c: bars for c in bank_codes})
    first = score_candidates(conn, client, sectors=["银行"])
    assert first["fetched"] == 3
    assert first["failed"] == []
    assert len(first["candidates"]) == 3
    for c in first["candidates"]:
        assert c["score"] is not None
        assert 0.0 <= c["score"]["total"] <= 1.0
        assert set(c["score"]["metrics"]) >= {"avg_amp_pct", "ann_vol_pct", "avg_turnover_20d"}
        assert c["score"]["asof_date"] == bars[-1]["trade_date"]
        assert len(c["score"]["components"]) == 5
    assert conn.execute("SELECT COUNT(*) AS n FROM scores").fetchone()["n"] == 3
    assert conn.execute("SELECT COUNT(*) AS n FROM bars").fetchone()["n"] == 3 * 260
    assert len(client.history_calls) == 1

    second = score_candidates(conn, client, sectors=["银行"])
    assert second["fetched"] == 0 and len(client.history_calls) == 1
    forced = score_candidates(conn, client, sectors=["银行"], force=True)
    assert forced["fetched"] == 3 and len(client.history_calls) == 2


def test_score_candidates_marks_failed_symbols_and_short_history(conn):
    end = today_cst().isoformat()
    client = FakeHithink({
        "600036.SH": make_bars(130, end=end),
        "601398.SH": make_bars(50, end=end),  # too short to score
        "601288.SH": [],
    })
    result = score_candidates(conn, client, sectors=["银行"])
    assert result["fetched"] == 3
    assert set(result["failed"]) == {"601398.SH", "601288.SH"}
    by_code = {c["thscode"]: c for c in result["candidates"]}
    assert by_code["600036.SH"]["score"] is not None
    assert by_code["601398.SH"]["score"] is None
    assert by_code["601288.SH"]["score"] is None


def test_dashboard_and_export(conn):
    add_to_watchlist(conn, "600036")
    bars = make_bars(160, end="2026-12-25")
    save_bars(conn, "600036.SH", bars)
    save_score(conn, "600036.SH", score_bars(bars))
    conn.commit()
    data = dashboard_data(conn)
    assert data["account"]["cash"] == 200000.0
    assert data["account"]["total_equity"] == 200000.0
    assert data["account"]["nav"] == 1.0
    assert data["risk"] == DEFAULT_RISK_SETTINGS
    assert data["risk_off"] is False
    w = data["watchlist"][0]
    assert w["thscode"] == "600036.SH"
    assert w["price"] == bars[-1]["close"]
    assert w["change_pct"] == round(bars[-1]["close"] / bars[-2]["close"] - 1, 5)
    assert w["score"] is not None and w["score"]["total"] > 0
    assert w["position"] is None and w["latest_decision"] is None
    assert data["pending_orders"] == [] and data["recent_trades"] == []
    assert data["recent_decisions"] == [] and data["equity"] == []
    assert data["latest_run"] is None

    bundle = export_bundle(conn)
    assert bundle["meta"]["app"] == "AI4Mooney"
    assert "不构成任何投资建议" in bundle["meta"]["disclaimer"]
    assert bundle["account"] == data["account"]
    assert bundle["watchlist"][0]["thscode"] == "600036.SH"
    assert set(bundle) >= {"meta", "account", "risk", "watchlist", "equity", "decisions", "orders", "trades"}


def test_dashboard_watchlist_position_shows_value_and_weight(conn):
    add_to_watchlist(conn, "600036.SH")
    bars = make_bars(160, end="2026-12-26")
    save_bars(conn, "600036.SH", bars)
    conn.execute("UPDATE accounts SET cash = 190000 WHERE id = 1")
    conn.execute(
        "INSERT INTO positions(account_id, thscode, shares, avg_cost, opened_at, updated_at) "
        "VALUES (1, '600036.SH', 100, ?, ?, ?)",
        (10.0, "2026-12-26T15:10:00+08:00", "2026-12-26T15:10:00+08:00"),
    )
    conn.commit()
    price = bars[-1]["close"]
    equity = 190000 + 100 * price
    data = dashboard_data(conn)
    pos = data["watchlist"][0]["position"]
    assert pos is not None
    assert pos["shares"] == 100
    assert pos["avg_cost"] == 10.0
    assert pos["market_value"] == pytest.approx(100 * price, abs=0.02)
    assert pos["weight"] == pytest.approx(100 * price / equity, abs=1e-4)
    assert pos["pnl"] == pytest.approx(100 * (price - 10.0), abs=0.02)
