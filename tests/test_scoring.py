from __future__ import annotations

import pytest

from app.scoring.tscore import (
    MIN_BARS,
    WEIGHTS,
    ScoringError,
    compute_indicators,
    score_bars,
    score_grade,
)
from tests.helpers import make_bars


def test_compute_indicators_basic():
    bars = make_bars(300, end="2026-12-25")
    ind = compute_indicators(bars)
    closes = [b["close"] for b in bars]
    assert ind["close"] == round(closes[-1], 3)
    assert ind["prev_close"] == round(closes[-2], 3)
    assert ind["ma5"] == round(sum(closes[-5:]) / 5, 3)
    assert ind["ma20"] == round(sum(closes[-20:]) / 20, 3)
    assert ind["ma60"] == round(sum(closes[-60:]) / 60, 3)
    assert ind["ma200"] == round(sum(closes[-200:]) / 200, 3)
    assert ind["rel_ma200"] == round(closes[-1] / (sum(closes[-200:]) / 200) - 1, 4)
    assert len(ind["recent_closes"]) == 10
    assert ind["recent_closes"][-1] == round(closes[-1], 2)
    for key in ("rsi14", "atr14_pct", "vr5", "ar1", "avg_amp_20d", "avg_turnover_20d",
                "high20", "low20", "high60", "low60", "drawdown_from_60d_high",
                "range_position_60d", "vol20_annualized", "vol250_annualized"):
        assert key in ind
    assert ind["high20"] >= ind["low20"]
    assert ind["high60"] >= ind["high20"] or ind["high60"] >= ind["low20"]


def test_compute_indicators_rejects_tiny_input():
    with pytest.raises(ScoringError):
        compute_indicators(make_bars(1))


def test_score_bars_structure_and_bounds():
    bars = make_bars(300, end="2026-12-25")
    result = score_bars(bars)
    assert 0.0 <= result["total"] <= 1.0
    assert result["asof_date"] == bars[-1]["trade_date"]
    assert result["bars"] == len(bars)
    comps = result["components"]
    assert [c["key"] for c in comps] == list(WEIGHTS)
    assert sum(c["weight"] for c in comps) == pytest.approx(1.0)
    assert all(0.0 <= c["score"] <= 1.0 for c in comps)
    assert all(c["detail"] for c in comps)
    assert sum(c["contribution"] for c in comps) == pytest.approx(result["total"], abs=2e-3)
    for key in ("bars", "avg_amp_pct", "ann_vol_pct", "vr5", "ar1", "rel_ma200_pct",
                "ret_period_pct", "max_drawdown_pct", "avg_turnover_20d", "cost_coverage",
                "recent_daily_returns_count"):
        assert key in result["metrics"]
    assert result["metrics"]["bars"] == len(bars)
    assert result["metrics"]["avg_turnover_20d"] > 0


def test_score_requires_min_bars():
    with pytest.raises(ScoringError, match=str(MIN_BARS)):
        score_bars(make_bars(MIN_BARS - 1))


def test_trend_component_rise_vs_fall():
    rising = score_bars(make_bars(300, drift=0.0015, wave=0.01))
    falling = score_bars(make_bars(300, drift=-0.0010, wave=0.01))
    trend_up = next(c for c in rising["components"] if c["key"] == "trend_health")
    trend_down = next(c for c in falling["components"] if c["key"] == "trend_health")
    assert trend_up["score"] > trend_down["score"]


def test_high_volatility_scores_have_more_amplitude_but_worse_risk():
    calm = score_bars(make_bars(300, wave=0.01, spread=0.004))
    wild = score_bars(make_bars(300, wave=0.16, spread=0.03))
    amp_calm = next(c for c in calm["components"] if c["key"] == "amplitude")["score"]
    amp_wild = next(c for c in wild["components"] if c["key"] == "amplitude")["score"]
    risk_calm = next(c for c in calm["components"] if c["key"] == "risk_control")["score"]
    risk_wild = next(c for c in wild["components"] if c["key"] == "risk_control")["score"]
    assert amp_wild >= amp_calm
    assert risk_wild <= risk_calm


def test_score_grade_thresholds():
    assert score_grade(0.80) == "高"
    assert score_grade(0.72) == "高"
    assert score_grade(0.70) == "较高"
    assert score_grade(0.62) == "较高"
    assert score_grade(0.55) == "中等"
    assert score_grade(0.52) == "中等"
    assert score_grade(0.51) == "偏低"
