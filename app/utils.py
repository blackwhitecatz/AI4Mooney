"""Small shared helpers: China time helpers, JSON helpers."""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

# A-share market uses China Standard Time all year (no DST).
CST = timezone(timedelta(hours=8))


def now_cst() -> datetime:
    return datetime.now(tz=CST)


def today_cst() -> date:
    return now_cst().date()


def iso_now() -> str:
    return now_cst().isoformat(timespec="seconds")


def cst_day_start_ms(d: date) -> int:
    return int(datetime.combine(d, time(0, 0), tzinfo=CST).timestamp() * 1000)


def cst_day_end_ms(d: date) -> int:
    return int(datetime.combine(d, time(23, 59, 59), tzinfo=CST).timestamp() * 1000)


def parse_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def safe_json_loads(text: str) -> Any:
    """Parse JSON that may be wrapped in markdown code fences."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            return json.loads(raw[start : end + 1])
        raise


def clip01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))
