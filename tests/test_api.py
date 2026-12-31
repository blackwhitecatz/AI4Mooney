from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.utils import CST

FIXED_NOW = datetime(2026, 12, 29, 15, 30, tzinfo=CST)


@pytest.fixture
def client(settings):
    app = create_app(settings, now_provider=lambda: FIXED_NOW)
    with TestClient(app) as c:
        yield c


def test_health_index_and_static(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["app"] == "AI4Mooney" and body["version"] == "0.1.0"
    r = client.get("/")
    assert r.status_code == 200
    assert "AI4Mooney" in r.text and "/static/app.js" in r.text
    assert 'data-days="30"' in r.text and 'id="toggle-trades"' in r.text
    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "showTradeMarkers" in js.text and "买卖点" in js.text
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/static/vendor/echarts.min.js").status_code == 200


def test_onboarding_and_candidates(client):
    r = client.get("/api/onboarding")
    assert r.status_code == 200
    data = r.json()
    assert data["has_watchlist"] is False
    assert data["watchlist"] == []
    assert data["max_watchlist"] == 5 and data["min_watchlist"] == 1
    assert len(data["sectors"]) == 8
    assert sum(s["count"] for s in data["sectors"]) == 23
    assert len(data["default_watchlist"]) == 5

    r = client.get("/api/candidates", params={"sectors": "银行,家电"})
    assert r.status_code == 200
    cand = r.json()["candidates"]
    assert len(cand) == 6
    assert {c["sector"] for c in cand} == {"银行", "家电"}
    assert all(set(c) >= {"thscode", "ticker", "name", "sector", "is_default", "score"} for c in cand)
    r = client.get("/api/candidates", params={"sector": "医药"})
    assert {c["name"] for c in r.json()["candidates"]} == {"恒瑞医药", "迈瑞医疗"}


def test_watchlist_crud_and_limits(client):
    assert client.get("/api/watchlist").json() == {"watchlist": []}
    r = client.post("/api/watchlist", json={"thscode": "600036"})
    assert r.status_code == 200
    body = r.json()
    assert body["item"]["thscode"] == "600036.SH" and body["item"]["name"] == "招商银行"
    assert len(body["watchlist"]) == 1
    assert client.post("/api/watchlist", json={"thscode": "600036.SH"}).status_code == 400
    r = client.delete("/api/watchlist/600036")
    assert r.status_code == 400 and "至少保留" in r.json()["detail"]
    for code in ("000333", "601088", "601318", "601899"):
        assert client.post("/api/watchlist", json={"thscode": code}).status_code == 200
    r = client.post("/api/watchlist", json={"thscode": "600519"})
    assert r.status_code == 400 and "最多 5 只" in r.json()["detail"]
    ob = client.get("/api/onboarding").json()
    assert ob["has_watchlist"] is True and len(ob["watchlist"]) == 5
    r = client.delete("/api/watchlist/601899")
    assert r.status_code == 200 and len(r.json()["watchlist"]) == 4
    r = client.post("/api/watchlist", json={"thscode": "600519"})
    assert r.status_code == 200 and len(r.json()["watchlist"]) == 5
    assert client.delete("/api/watchlist/600519").status_code == 200
    r = client.delete("/api/watchlist/bad-code")
    assert r.status_code == 400
    # unknown code requires a configured data client
    r = client.post("/api/watchlist", json={"thscode": "600000"})
    assert r.status_code == 400 and "数据源" in r.json()["detail"]
    r = client.get("/api/stocks/search", params={"q": "招商"})
    assert r.status_code == 200
    assert r.json()["results"][0]["thscode"] == "600036.SH"


def test_history_validation_and_rows(client, settings):
    from app.db import connect

    empty_history = client.get("/api/stocks/600036/history").json()
    assert empty_history["bars"] == [] and empty_history["trades"] == []
    r = client.get("/api/stocks/600036/history", params={"limit": 10})
    assert r.status_code == 422
    assert client.get("/api/stocks/abc/history").status_code == 400
    conn = connect(settings.db_path)
    try:
        rows = [
            ("2026-12-24", 10.0, 10.5, 9.9, 10.2, 1000, 10200.0),
            ("2026-12-25", 10.2, 10.8, 10.1, 10.6, 1200, 12720.0),
        ]
        conn.executemany(
            "INSERT INTO bars(thscode, trade_date, open, high, low, close, volume, turnover) "
            "VALUES ('600036.SH', ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute(
            "INSERT INTO trades(order_id, account_id, thscode, side, trade_date, quantity, price, "
            "gross_amount, fee, net_amount, realized_pnl, created_at) "
            "VALUES (1, 1, '600036.SH', 'buy', '2026-12-25', 200, 10.6, 2120.0, 5.0, -2125.0, 0.0, "
            "'2026-12-25T09:30:00+08:00')"
        )
        conn.execute(
            "INSERT INTO trades(order_id, account_id, thscode, side, trade_date, quantity, price, "
            "gross_amount, fee, net_amount, realized_pnl, created_at) "
            "VALUES (2, 1, '000333.SZ', 'sell', '2026-12-25', 100, 90.0, 9000.0, 5.0, 8995.0, 10.0, "
            "'2026-12-25T09:30:00+08:00')"
        )
        conn.commit()
    finally:
        conn.close()
    r = client.get("/api/stocks/600036/history", params={"limit": 20})
    assert r.status_code == 200
    data = r.json()
    assert data["thscode"] == "600036.SH" and data["name"] == "招商银行"
    assert [b["trade_date"] for b in data["bars"]] == ["2026-12-24", "2026-12-25"]
    assert data["bars"][-1]["close"] == 10.6
    assert data["trades"] == [{
        "id": 1, "order_id": 1, "side": "buy", "trade_date": "2026-12-25",
        "quantity": 200, "price": 10.6, "fee": 5.0, "realized_pnl": 0.0,
    }]


def test_risk_get_and_put_validation(client):
    risk = client.get("/api/risk").json()["risk"]
    assert risk["max_position_pct"] == 0.35 and risk["stop_loss_pct"] == 0.1
    r = client.put("/api/risk", json={"max_position_pct": 0.5, "min_cash_pct": 0.05})
    assert r.status_code == 200
    risk = r.json()["risk"]
    assert risk["max_position_pct"] == 0.5 and risk["min_cash_pct"] == 0.05
    assert risk["max_trade_pct"] == 0.2  # untouched
    cases = [
        ({"max_position_pct": 0.01}, "单票仓位上限"),
        ({"max_trade_pct": 0.0}, "单笔交易上限"),
        ({"min_cash_pct": 0.95}, "最低现金比例"),
        ({"max_drawdown_pct": 0.0}, "最大回撤阈值"),
        ({"stop_loss_pct": -0.1}, "止损线"),
        ({"take_profit_pct": 4.0}, "止盈线"),
    ]
    for payload, keyword in cases:
        r = client.put("/api/risk", json=payload)
        assert r.status_code == 400, payload
        assert keyword in r.json()["detail"]
    # zero disables stop-loss / take-profit
    r = client.put("/api/risk", json={"stop_loss_pct": 0, "take_profit_pct": 0})
    assert r.status_code == 200 and r.json()["risk"]["stop_loss_pct"] == 0.0
    assert client.get("/api/risk").json()["risk"]["stop_loss_pct"] == 0.0


def test_settings_get_and_put(client):
    data = client.get("/api/settings").json()
    assert data["app_version"] == "0.1.0"
    assert data["run_time"] == "15:10"
    assert data["model"] == "deepseek-flash"
    assert data["keys"] == {"deepseek": False, "hithink": False}
    assert data["scheduler"]["task_name"] == "AI4Mooney_Daily"
    assert isinstance(data["scheduler"]["installed"], bool)
    r = client.put("/api/settings", json={"run_time": "25:00"})
    assert r.status_code == 400 and "HH:MM" in r.json()["detail"]
    assert client.put("/api/settings", json={"run_time": "9:5"}).status_code == 400
    r = client.put("/api/settings", json={"run_time": "09:30"})
    assert r.status_code == 400 and "15:10" in r.json()["detail"]
    assert client.get("/api/settings").json()["run_time"] == "15:10"
    r = client.put("/api/settings", json={"run_time": "15:30"})
    assert r.status_code == 200 and r.json()["run_time"] == "15:30"
    assert "install_task.ps1" in r.json()["note"]
    assert client.get("/api/settings").json()["run_time"] == "15:30"


def test_run_blocked_before_earliest_time(settings):
    early = datetime(2026, 12, 29, 14, 39, tzinfo=CST)
    app = create_app(settings, now_provider=lambda: early)
    with TestClient(app) as c:
        assert c.post("/api/watchlist", json={"thscode": "600036"}).status_code == 200
        r = c.post("/api/run/daily", json={"force": True})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "skipped"
        assert "未到运行时间" in body["message"]
        assert "15:10" in body["message"] and "14:39" in body["message"]
        d = c.get("/api/dashboard").json()
        assert d["latest_run"] is None
        assert d["job_running"] is False


def test_dashboard_initial_and_run_without_keys(client):
    d = client.get("/api/dashboard").json()
    assert d["account"]["cash"] == 200000.0
    assert d["account"]["total_equity"] == 200000.0
    assert d["account"]["nav"] == 1.0
    assert d["risk_off"] is False and d["job_running"] is False
    assert d["watchlist"] == [] and d["pending_orders"] == []
    assert d["recent_trades"] == [] and d["recent_decisions"] == [] and d["equity"] == []
    assert d["latest_run"] is None

    # no keys: score refresh is rejected with a helpful message
    r = client.post("/api/scores/refresh", json={"sectors": ["银行"]})
    assert r.status_code == 400 and "HITHINK_FINANCE_API_KEY" in r.json()["detail"]

    # empty watchlist fails before key validation
    r = client.post("/api/run/daily", json={"force": False})
    assert r.status_code == 400 and "观察池为空" in r.json()["detail"]
    assert client.post("/api/watchlist", json={"thscode": "600036"}).status_code == 200
    r = client.post("/api/run/daily", json={"force": False})
    assert r.status_code == 400 and "HITHINK_FINANCE_API_KEY" in r.json()["detail"]
    d = client.get("/api/dashboard").json()
    assert d["latest_run"]["status"] == "failed"
    assert d["job_running"] is False


def test_records_export_and_missing_decision(client):
    assert client.get("/api/decisions").json() == {"decisions": []}
    assert client.get("/api/orders").json() == {"orders": []}
    assert client.get("/api/trades").json() == {"trades": []}
    assert client.get("/api/equity").json() == {"equity": []}
    r = client.get("/api/decisions/123")
    assert r.status_code == 404 and "不存在" in r.json()["detail"]
    r = client.get("/api/export")
    assert r.status_code == 200
    data = r.json()
    assert data["meta"]["app"] == "AI4Mooney"
    assert data["meta"]["version"] == "0.1.0"
    assert data["account"]["initial_capital"] == 200000.0
    assert set(data) >= {"meta", "account", "risk", "watchlist", "equity", "decisions", "orders", "trades"}
