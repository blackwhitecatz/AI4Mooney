"""Explainable "做T推荐度" (T-trading suitability) scoring.

This is a *historical characteristic* score in [0, 1], NOT a return forecast
and NOT investment advice. It answers: "given this stock's past price
behaviour, is it a reasonable candidate for range / swing trading?"

Five weighted components (weights sum to 1):
  amplitude (25%)       daily high-low range: enough room to trade around a base
  mean_reversion (25%)  variance ratio VR5 < 1 and negative AR(1): dips tend to bounce
  trend_health (20%)    above 200-day MA and positive long-run return: no falling knife
  liquidity (15%)       average daily turnover: can enter/exit without impact
  risk_control (15%)    smaller max drawdown and volatility
"""
from __future__ import annotations

import math
import statistics
from typing import Any

from app.utils import clip01

MIN_BARS = 120
ROUND_TRIP_COST = 0.0025  # ~0.25%: commission + stamp duty + transfer + 0.05% slippage each side

WEIGHTS = {
    "amplitude": 0.25,
    "mean_reversion": 0.25,
    "trend_health": 0.20,
    "liquidity": 0.15,
    "risk_control": 0.15,
}

LABELS = {
    "amplitude": "振幅空间",
    "mean_reversion": "均值回归",
    "trend_health": "趋势健康",
    "liquidity": "流动性",
    "risk_control": "回撤/波动控制",
}


class ScoringError(ValueError):
    pass


def _safe_returns(closes: list[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes)) if closes[i - 1]]


def _variance_ratio(closes: list[float], k: int = 5) -> float:
    if len(closes) < k + 3:
        return 1.0
    logs = [math.log(c) for c in closes if c > 0]
    rets = [logs[i] - logs[i - 1] for i in range(1, len(logs))]
    if len(rets) < k + 2:
        return 1.0
    var1 = statistics.variance(rets)
    if var1 <= 0:
        return 1.0
    sums = [sum(rets[i : i + k]) for i in range(len(rets) - k + 1)]
    var_k = statistics.variance(sums)
    return var_k / (k * var1)


def _autocorr(rets: list[float]) -> float:
    if len(rets) < 10:
        return 0.0
    x = rets[1:]
    y = rets[:-1]
    mx = sum(x) / len(x)
    my = sum(y) / len(y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y))
    vx = sum((a - mx) ** 2 for a in x)
    vy = sum((b - my) ** 2 for b in y)
    if vx <= 0 or vy <= 0:
        return 0.0
    return cov / math.sqrt(vx * vy)


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _r(value: float | None, digits: int = 4) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def compute_indicators(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """Indicators used in the daily AI briefing (all computed from daily bars)."""
    if len(bars) < 2:
        raise ScoringError("K线数据不足，无法计算指标")
    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    turnovers = [float(b.get("turnover") or 0) for b in bars]
    n = len(closes)
    last = closes[-1]

    def ma(window: int) -> float | None:
        return sum(closes[-window:]) / window if n >= window else None

    def ret(days: int) -> float | None:
        return last / closes[-days - 1] - 1.0 if n > days and closes[-days - 1] else None

    def stdev_ret(window: int) -> float | None:
        r = _safe_returns(closes[-(window + 1) :])
        return statistics.stdev(r) if len(r) >= 2 else None

    rsi = _rsi(closes)
    # 14-day average true range as % of last close
    trs: list[float] = []
    for i in range(max(1, n - 14), n):
        prev = closes[i - 1]
        trs.append(max(highs[i] - lows[i], abs(highs[i] - prev), abs(lows[i] - prev)))
    atr_pct = (sum(trs) / len(trs)) / last if trs and last else None

    recent_closes = closes[-251:]
    recent_bars = bars[-250:]
    amps: list[float] = []
    for i in range(max(1, n - 250), n):
        prev = closes[i - 1]
        if prev:
            amps.append((highs[i] - lows[i]) / prev)
    avg_amp_20 = None
    if len(amps) >= 20:
        avg_amp_20 = sum(amps[-20:]) / 20

    hi60 = max(highs[-60:]) if n >= 60 else max(highs)
    lo60 = min(lows[-60:]) if n >= 60 else min(lows)
    hi20 = max(highs[-20:]) if n >= 20 else max(highs)
    lo20 = min(lows[-20:]) if n >= 20 else min(lows)
    avg_turnover_20 = sum(turnovers[-20:]) / min(20, n)

    vr5 = _variance_ratio(recent_closes, 5)
    ar1 = _autocorr(_safe_returns(recent_closes))
    vol250 = stdev_ret(250)

    return {
        "close": _r(last, 3),
        "prev_close": _r(closes[-2], 3),
        "change_pct": _r((last / closes[-2] - 1.0) if closes[-2] else None, 4),
        "ma5": _r(ma(5), 3),
        "ma20": _r(ma(20), 3),
        "ma60": _r(ma(60), 3),
        "ma200": _r(ma(200), 3),
        "rel_ma200": _r((last / ma(200) - 1.0) if ma(200) else None, 4),
        "ret_5d": _r(ret(5), 4),
        "ret_20d": _r(ret(20), 4),
        "ret_60d": _r(ret(60), 4),
        "rsi14": _r(rsi, 2),
        "atr14_pct": _r(atr_pct, 4),
        "vr5": _r(vr5, 3),
        "ar1": _r(ar1, 3),
        "avg_amp_20d": _r(avg_amp_20, 4),
        "avg_turnover_20d": _r(avg_turnover_20, 0),
        "high20": _r(hi20, 3),
        "low20": _r(lo20, 3),
        "high60": _r(hi60, 3),
        "low60": _r(lo60, 3),
        "drawdown_from_60d_high": _r((last / hi60 - 1.0) if hi60 else None, 4),
        "range_position_60d": _r(((last - lo60) / (hi60 - lo60)) if hi60 > lo60 else None, 3),
        "vol20_annualized": _r((stdev_ret(20) or 0.0) * math.sqrt(252), 4),
        "vol250_annualized": _r((vol250 or 0.0) * math.sqrt(252), 4),
        "recent_closes": [round(c, 2) for c in closes[-10:]],
    }


def score_bars(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute the T-suitability score from ascending daily bars.

    `bars` need at least MIN_BARS rows; extra history beyond ~3 years is ignored
    for the behaviour metrics, while drawdown / trend use all supplied history.
    """
    if len(bars) < MIN_BARS:
        raise ScoringError(f"历史K线不足 {MIN_BARS} 根（当前 {len(bars)} 根），无法可靠评分")

    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    turnovers = [float(b.get("turnover") or 0) for b in bars]
    n = len(closes)
    last = closes[-1]

    # --- raw metrics -----------------------------------------------------
    amps: list[float] = []
    for i in range(max(1, n - 250), n):
        prev = closes[i - 1]
        if prev > 0:
            amps.append((highs[i] - lows[i]) / prev)
    avg_amp = sum(amps) / len(amps) if amps else 0.0

    recent_closes = closes[-251:]
    recent_bars_for_ret = bars[-251:]
    recent_rets = _safe_returns(recent_closes)
    vol_daily = statistics.stdev(recent_rets) if len(recent_rets) >= 2 else 0.0
    vol_annual = vol_daily * math.sqrt(252)
    vr5 = _variance_ratio(recent_closes, 5)
    ar1 = _autocorr(recent_rets)

    ma200 = sum(closes[-200:]) / 200 if n >= 200 else sum(closes) / n
    rel_ma200 = last / ma200 - 1.0 if ma200 else 0.0
    ret_full = last / closes[0] - 1.0 if closes[0] else 0.0
    recent_full_rets = _safe_returns([float(b["close"]) for b in recent_bars_for_ret]) if recent_bars_for_ret else []

    # max drawdown on closes from the provided history
    peak = closes[0]
    mdd = 0.0
    for c in closes:
        peak = max(peak, c)
        if peak > 0:
            mdd = max(mdd, 1.0 - c / peak)

    avg_turnover_20 = sum(turnovers[-20:]) / min(20, n)

    # --- component scores (all clipped to [0, 1]) -------------------------
    amp_pct = avg_amp * 100.0
    s_amp = clip01((amp_pct - 1.2) / (3.5 - 1.2))

    s_mr = 0.55 * clip01((1.0 - vr5) / 0.20) + 0.45 * clip01((-ar1) / 0.10)

    s_trend = 0.60 * clip01((rel_ma200 + 0.15) / 0.35) + 0.40 * clip01((ret_full + 0.20) / 0.80)

    if avg_turnover_20 > 0:
        s_liq = clip01(math.log10(max(avg_turnover_20, 1e7) / 1e7) / math.log10(2000.0))
    else:
        s_liq = 0.0

    s_risk = 0.5 * clip01(1.0 - mdd / 0.50) + 0.5 * clip01((0.45 - vol_annual) / 0.25)

    raw_scores = {
        "amplitude": s_amp,
        "mean_reversion": s_mr,
        "trend_health": s_trend,
        "liquidity": s_liq,
        "risk_control": s_risk,
    }
    total = sum(WEIGHTS[k] * v for k, v in raw_scores.items())

    details = {
        "amplitude": f"近250日日均振幅 {amp_pct:.2f}%（1.2%以下得0分，3.5%以上满分）；双边成本约{ROUND_TRIP_COST*100:.2f}%",
        "mean_reversion": f"VR5={vr5:.2f}（<1 均值回归），AR(1)={ar1:.3f}（越负越好）",
        "trend_health": f"现价相对MA200 {rel_ma200*100:+.1f}%，区间累计收益 {ret_full*100:+.1f}%",
        "liquidity": f"近20日日均成交额 {avg_turnover_20/1e8:.2f} 亿元（对数映射，2000亿满分）",
        "risk_control": f"区间最大回撤 {mdd*100:.1f}%，年化波动 {vol_annual*100:.1f}%",
    }

    components = [
        {
            "key": key,
            "label": LABELS[key],
            "score": round(raw_scores[key], 4),
            "weight": WEIGHTS[key],
            "contribution": round(raw_scores[key] * WEIGHTS[key], 4),
            "detail": details[key],
        }
        for key in WEIGHTS
    ]

    metrics = {
        "bars": n,
        "avg_amp_pct": round(amp_pct, 3),
        "ann_vol_pct": round(vol_annual * 100.0, 3),
        "vr5": round(vr5, 4),
        "ar1": round(ar1, 4),
        "rel_ma200_pct": round(rel_ma200 * 100.0, 3),
        "ret_period_pct": round(ret_full * 100.0, 3),
        "max_drawdown_pct": round(mdd * 100.0, 3),
        "avg_turnover_20d": round(avg_turnover_20, 2),
        "cost_coverage": round(amp_pct / (ROUND_TRIP_COST * 100.0), 2),
        "recent_daily_returns_count": len(recent_full_rets),
    }

    return {
        "total": round(total, 4),
        "components": components,
        "metrics": metrics,
        "asof_date": str(bars[-1]["trade_date"]),
        "bars": n,
    }


def score_grade(total: float) -> str:
    """Human-friendly grade for the UI."""
    if total >= 0.72:
        return "高"
    if total >= 0.62:
        return "较高"
    if total >= 0.52:
        return "中等"
    return "偏低"
