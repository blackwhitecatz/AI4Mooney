"""Deterministic test data and fakes (no network, no real LLM calls)."""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from app.strategy.deepseek import StrategyError


def business_days(start: str, end: str) -> list[date]:
    cur = date.fromisoformat(start)
    stop = date.fromisoformat(end)
    out: list[date] = []
    while cur <= stop:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def trading_days_ending(end: str, count: int) -> list[str]:
    cur = date.fromisoformat(end)
    out: list[str] = []
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur -= timedelta(days=1)
    return list(reversed(out))


def make_bars(
    n: int = 300,
    end: str = "2026-12-25",
    start: float = 10.0,
    drift: float = 0.0006,
    wave: float = 0.04,
    period: int = 20,
    spread: float = 0.012,
    turnover: float = 1.2e9,
    last_bar: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """A pseudo-random-walk-free OHLCV series ending at `end` (weekdays only)."""
    days = trading_days_ending(end, n)
    bars: list[dict[str, Any]] = []
    prev = start
    for i, d in enumerate(days):
        close = start * max(0.2, 1.0 + drift * i) * (1.0 + wave * math.sin(2 * math.pi * i / period))
        open_ = prev * (1.0 + 0.001 * math.cos(i * 1.3))
        high = max(open_, close) * (1.0 + spread)
        low = min(open_, close) * (1.0 - spread)
        bars.append(
            {
                "trade_date": d,
                "open": round(open_, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "close": round(close, 2),
                "volume": 2_000_000,
                "turnover": turnover * (0.8 + 0.4 * abs(math.sin(i))),
            }
        )
        prev = close
    if last_bar:
        bars[-1].update(last_bar)
    return bars


def series_bars(
    start: str = "2026-01-05",
    end: str = "2026-12-31",
    start_price: float = 10.0,
    drift: float = 0.0006,
    wave: float = 0.04,
    period: int = 20,
    spread: float = 0.012,
    overrides: dict[str, dict[str, Any]] | None = None,
    turnover: float = 1.2e9,
) -> dict[str, dict[str, Any]]:
    """Date -> bar map generated once; keeps continuity across consecutive daily jobs."""
    days = business_days(start, end)
    bars: dict[str, dict[str, Any]] = {}
    prev = start_price
    for i, d in enumerate(days):
        close = start_price * max(0.2, 1.0 + drift * i) * (1.0 + wave * math.sin(2 * math.pi * i / period))
        open_ = prev * (1.0 + 0.001 * math.cos(i * 1.3))
        high = max(open_, close) * (1.0 + spread)
        low = min(open_, close) * (1.0 - spread)
        bar = {
            "trade_date": d.isoformat(),
            "open": round(open_, 2),
            "high": round(high, 2),
            "low": round(low, 2),
            "close": round(close, 2),
            "volume": 2_000_000,
            "turnover": turnover * (0.8 + 0.4 * abs(math.sin(i))),
        }
        if overrides and d.isoformat() in overrides:
            bar.update(overrides[d.isoformat()])
        bars[d.isoformat()] = bar
        prev = close
    return bars


def bars_until(series: dict[str, dict[str, Any]], end: str, n: int = 170) -> list[dict[str, Any]]:
    return [dict(series[d]) for d in sorted(series) if d <= end][-n:]


class FakeHithink:
    """Stands in for HithinkClient in unit tests."""

    def __init__(self, bars_by_code: dict[str, list[dict[str, Any]]], news: list[dict[str, Any]] | None = None):
        self.bars_by_code = bars_by_code
        self.news = news or []
        self.history_calls: list[tuple[list[str], Any, Any]] = []
        self.news_calls: list[str] = []
        self.closed = False

    def historical_batch(self, codes: list[str], start: Any, end: Any, adjust: str = "forward"):
        self.history_calls.append((list(codes), start, end))
        return {c: [dict(b) for b in self.bars_by_code.get(c, [])] for c in codes}

    def snapshot(self, codes: list[str]):
        return [{"thscode": c, "name": f"测试股{c.split('.')[0]}"} for c in codes]

    def search(self, query: str, limit: int = 10):
        return []

    def stock_news(self, thscode: str, size: int = 5):
        self.news_calls.append(thscode)
        return list(self.news)[:size]

    def trading_days(self):
        return set()

    def close(self) -> None:
        self.closed = True


class FakeAdvisor:
    """Stands in for DeepSeekAdvisor. `plan` maps code -> {"action", "quantity"}."""

    def __init__(self, plan: dict[str, dict[str, Any]] | None = None, fail: bool = False):
        self.plan = plan or {}
        self.fail = fail
        self.calls: list[str] = []
        self.closed = False

    def decide(self, stock, bars, position, state, params, news=None):
        self.calls.append(stock["thscode"])
        if self.fail:
            raise StrategyError("模拟 AI 故障")
        item = self.plan.get(stock["thscode"], {"action": "hold", "quantity": 0})
        return {
            "action": item.get("action", "hold"),
            "quantity": int(item.get("quantity", 0)),
            "confidence": 0.6,
            "reason": "测试决策",
            "invalidation": "测试失效条件",
            "model": "fake-model",
            "prompt_version": "test",
            "input_summary": {"test": True},
            "raw_response": "{}",
        }

    def close(self) -> None:
        self.closed = True
