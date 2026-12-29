from __future__ import annotations

import json

import pytest

from app.strategy.deepseek import (
    DeepSeekAdvisor,
    StrategyError,
    build_input_summary,
    normalize_decision,
)
from app.utils import safe_json_loads
from tests.helpers import make_bars


def test_normalize_decision_english_and_chinese():
    d = normalize_decision({"action": "买入", "quantity": "200", "confidence": 0.8,
                            "reason": "均线企稳", "invalidation": "跌破前低"})
    assert d["action"] == "buy"
    assert d["quantity"] == 200
    assert d["confidence"] == 0.8
    assert d["reason"] == "均线企稳"
    assert normalize_decision({"action": "SELL", "quantity": 100.0})["quantity"] == 100
    assert normalize_decision({"action": "观望", "quantity": 500})["quantity"] == 0
    assert normalize_decision({"action": "卖出", "quantity": -5})["quantity"] == 0
    assert normalize_decision({"action": "buy", "quantity": 100, "confidence": 9})["confidence"] == 1.0
    assert normalize_decision({"action": "buy", "quantity": 100, "confidence": "x"})["confidence"] == 0.0
    long = normalize_decision({"action": "hold", "quantity": 0, "reason": "a\n" + "b" * 600})
    assert "\n" not in long["reason"]
    assert len(long["reason"]) <= 500


def test_normalize_decision_rejects_bad_payloads():
    with pytest.raises(StrategyError):
        normalize_decision("not a dict")
    with pytest.raises(StrategyError):
        normalize_decision({"action": "short"})
    with pytest.raises(StrategyError):
        normalize_decision({"action": "buy", "quantity": "many"})


def test_safe_json_loads_handles_fences_and_noise():
    assert safe_json_loads('```json\n{"action": "hold"}\n```') == {"action": "hold"}
    assert safe_json_loads('前言 {"a": 1} 后记') == {"a": 1}


def test_build_input_summary_contains_decision_context():
    bars = make_bars(300, end="2026-12-25")
    stock = {"thscode": "600036.SH", "name": "招商银行", "sector": "银行"}
    state = {"cash": 100000.0, "total_equity": 200000.0, "drawdown": 0.02, "risk_off": False}
    params = {"max_position_pct": 0.35, "max_trade_pct": 0.2, "min_cash_pct": 0.1,
              "max_drawdown_pct": 0.15, "stop_loss_pct": 0.1, "take_profit_pct": 0.3}
    news = [{"publish_time_ms": 1766500000000, "source": "测试源", "title": "公司公告",
             "summary": "摘要内容"}]
    payload = build_input_summary(stock, bars, {"shares": 1000, "avg_cost": 10.0}, state, params, news)
    assert payload["date"] == "2026-12-25"
    assert payload["stock"]["thscode"] == "600036.SH"
    assert payload["price_data"]["close"] == bars[-1]["close"]
    assert payload["price_data"]["ma200"] is not None
    assert payload["price_data"]["avg_turnover_20d_yi"] > 0
    assert payload["position"] == {"shares": 1000, "avg_cost": 10.0}
    assert payload["account"]["risk_off"] is False
    assert payload["risk_rules"] == params
    assert payload["t_score"]["total"] == pytest.approx(payload["t_score"]["total"])
    assert set(payload["t_score"]["components"]) == {
        "amplitude", "mean_reversion", "trend_health", "liquidity", "risk_control"
    }
    assert payload["recent_news"][0]["title"] == "公司公告"
    # payload must be JSON serializable (it is embedded into the chat prompt)
    json.dumps(payload, ensure_ascii=False)


def test_build_input_summary_short_history_degrades_gracefully():
    bars = make_bars(30, end="2026-12-25")
    payload = build_input_summary(
        {"thscode": "600036.SH", "name": "招商银行", "sector": "银行"},
        bars, None, {"cash": 1.0, "total_equity": 1.0, "drawdown": 0.0, "risk_off": False},
        {"max_position_pct": 0.35, "max_trade_pct": 0.2, "min_cash_pct": 0.1,
         "max_drawdown_pct": 0.15, "stop_loss_pct": 0.1, "take_profit_pct": 0.3},
        [],
    )
    assert payload["t_score"] is None
    assert payload["price_data"]["ma200"] is None


def test_advisor_requires_key():
    with pytest.raises(StrategyError):
        DeepSeekAdvisor("")


def test_advisor_decide_parses_model_content():
    bars = make_bars(300, end="2026-12-25")
    advisor = DeepSeekAdvisor("test-key")
    captured: list[list[dict[str, str]]] = []

    def fake_chat(messages):
        captured.append(messages)
        return '```json\n{"action": "buy", "quantity": 300, "confidence": 0.7, "reason": "测试", "invalidation": "测试"}\n```'

    advisor._chat = fake_chat  # type: ignore[method-assign]
    try:
        decision = advisor.decide(
            {"thscode": "600036.SH", "name": "招商银行", "sector": "银行"},
            bars, None,
            {"cash": 200000.0, "total_equity": 200000.0, "drawdown": 0.0, "risk_off": False},
            {"max_position_pct": 0.35, "max_trade_pct": 0.2, "min_cash_pct": 0.1,
             "max_drawdown_pct": 0.15, "stop_loss_pct": 0.1, "take_profit_pct": 0.3},
            [],
        )
    finally:
        advisor.close()
    assert decision["action"] == "buy" and decision["quantity"] == 300
    assert decision["model"] == "deepseek-flash"
    assert decision["prompt_version"] == "v0.1"
    assert decision["raw_response"].startswith("```json")
    assert decision["input_summary"]["stock"]["thscode"] == "600036.SH"
    assert len(captured) == 1
    assert captured[0][0]["role"] == "system"
    assert "不要执行" in captured[0][0]["content"]
    assert captured[0][1]["role"] == "user"


def test_advisor_decide_invalid_json_raises():
    bars = make_bars(300, end="2026-12-25")
    advisor = DeepSeekAdvisor("test-key", output_retries=0, retry_delay=0.0)
    advisor._chat = lambda messages: "这不是 JSON"  # type: ignore[method-assign]
    try:
        with pytest.raises(StrategyError, match="无法解析"):
            advisor.decide(
                {"thscode": "600036.SH", "name": "招商银行", "sector": "银行"},
                bars, None,
                {"cash": 1.0, "total_equity": 1.0, "drawdown": 0.0, "risk_off": False},
                {"max_position_pct": 0.35, "max_trade_pct": 0.2, "min_cash_pct": 0.1,
                 "max_drawdown_pct": 0.15, "stop_loss_pct": 0.1, "take_profit_pct": 0.3},
                [],
            )
    finally:
        advisor.close()


def test_advisor_retries_truncated_json_then_succeeds():
    bars = make_bars(300, end="2026-12-25")
    advisor = DeepSeekAdvisor("test-key", output_retries=2, retry_delay=0.0)
    responses = iter([
        '{"action": "',
        '{"action": "hold", "quantity": 0, "confidence": 0.5, "reason": "重试成功", "invalidation": "无"}',
    ])
    captured: list[list[dict[str, str]]] = []

    def fake_chat(messages):
        captured.append([dict(m) for m in messages])
        return next(responses)

    advisor._chat = fake_chat  # type: ignore[method-assign]
    try:
        decision = advisor.decide(
            {"thscode": "600036.SH", "name": "招商银行", "sector": "银行"},
            bars, None,
            {"cash": 200000.0, "total_equity": 200000.0, "drawdown": 0.0, "risk_off": False},
            {"max_position_pct": 0.35, "max_trade_pct": 0.2, "min_cash_pct": 0.1,
             "max_drawdown_pct": 0.15, "stop_loss_pct": 0.1, "take_profit_pct": 0.3},
            [],
        )
    finally:
        advisor.close()
    assert decision["action"] == "hold" and decision["reason"] == "重试成功"
    assert len(captured) == 2
    assert captured[1][-1]["role"] == "user"
    assert "完整" in captured[1][-1]["content"]
    assert decision["raw_response"].startswith('{"action": "hold"')
