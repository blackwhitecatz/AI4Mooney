from __future__ import annotations

import pytest

from app.risk import RiskParams, estimate_buy_fee, forced_exit_reason, validate_decision


def buy_allowed(**overrides):
    args = dict(action="buy", quantity=1000, price=10.0, shares_held=0, cash=200000.0,
                equity=200000.0, risk_off=False, params=RiskParams())
    args.update(overrides)
    return validate_decision(**args)


def test_normal_buy_allowed():
    r = buy_allowed()
    assert r["allowed"] is True
    assert r["quantity"] == 1000
    assert r["note"] == ""


def test_buy_clamped_by_max_trade_pct():
    r = buy_allowed(quantity=5000)
    assert r["allowed"] is True
    assert r["quantity"] == 4000  # 20% * 200000 / 10
    assert "单笔交易上限" in r["note"]


def test_buy_not_multiple_of_lot_is_rounded_down():
    r = buy_allowed(quantity=1050)
    assert r["allowed"] is True
    assert r["quantity"] == 1000
    assert "整手" in r["note"]


def test_buy_rejected_when_risk_off():
    r = buy_allowed(risk_off=True)
    assert r["allowed"] is False
    assert r["quantity"] == 0
    assert "回撤" in r["note"]


def test_buy_clamped_by_position_cap():
    # already holds 60,000 CNY of the stock; 35% of 200k = 70,000 -> only 1,000 more shares
    r = buy_allowed(quantity=2000, shares_held=6000, cash=140000.0, equity=200000.0)
    assert r["allowed"] is True
    assert r["quantity"] == 1000
    assert "单票仓位上限" in r["note"]


def test_buy_limited_by_min_cash_reserve():
    # cash=25,000, equity=200,000, min cash 20,000 -> budget ~5,000 -> ~400 shares after fees
    r = buy_allowed(quantity=1000, cash=25000.0, equity=200000.0)
    assert r["allowed"] is True
    assert r["quantity"] in (400, 500)
    assert r["quantity"] * 10.0 + estimate_buy_fee(r["quantity"] * 10.0) <= 5000.0 + 1e-6
    assert "最低现金保留" in r["note"]


def test_buy_rejected_below_one_lot():
    assert buy_allowed(quantity=50)["allowed"] is False
    r = buy_allowed(quantity=1000, cash=20500.0, equity=200000.0)
    assert r["allowed"] is False
    assert "不足 1 手" in r["note"]


def test_buy_rejected_for_invalid_price_or_equity():
    assert buy_allowed(price=0)["allowed"] is False
    assert buy_allowed(equity=0)["allowed"] is False
    assert buy_allowed(quantity=0)["allowed"] is False
    assert buy_allowed(action="hold")["allowed"] is False


def test_sell_rules():
    p = RiskParams()
    r = validate_decision("sell", 500, 10.0, 1000, 50000.0, 60000.0, True, p)
    assert r["allowed"] is True and r["quantity"] == 500 and r["note"] == ""
    # selling is allowed even when risk_off (only buys are blocked)
    r = validate_decision("sell", 5000, 10.0, 1000, 50000.0, 60000.0, True, p)
    assert r["allowed"] is True and r["quantity"] == 1000
    assert "全部" in r["note"]
    r = validate_decision("sell", 0, 10.0, 1000, 50000.0, 60000.0, False, p)
    assert r["allowed"] is False
    r = validate_decision("sell", 100, 10.0, 0, 50000.0, 60000.0, False, p)
    assert r["allowed"] is False and "无持仓" in r["note"]
    r = validate_decision("sell", 50, 10.0, 100, 50000.0, 60000.0, False, p)
    assert r["allowed"] is False
    # odd lots can only be sold by closing the whole position
    r = validate_decision("sell", 150, 10.0, 150, 50000.0, 60000.0, False, p)
    assert r["allowed"] is True and r["quantity"] == 150
    r = validate_decision("sell", 120, 10.0, 150, 50000.0, 60000.0, False, p)
    assert r["allowed"] is True and r["quantity"] == 100


def test_forced_exit_reason():
    p = RiskParams()
    assert forced_exit_reason(10.0, 8.9, 500, p).startswith("风控止损")
    assert forced_exit_reason(10.0, 13.1, 500, p).startswith("风控止盈")
    assert forced_exit_reason(10.0, 10.5, 500, p) is None
    assert forced_exit_reason(10.0, 8.0, 0, p) is None
    assert forced_exit_reason(10.0, 0.0, 500, p) is None
    assert forced_exit_reason(10.0, 8.9, 500, RiskParams(stop_loss_pct=0.0)) is None
    assert forced_exit_reason(10.0, 20.0, 500, RiskParams(take_profit_pct=0.0)) is None


def test_estimate_buy_fee_minimum_and_rate():
    assert estimate_buy_fee(0) == 0.0
    assert estimate_buy_fee(10000) == pytest.approx(5.1)
    assert estimate_buy_fee(100000) == pytest.approx(26.0)
