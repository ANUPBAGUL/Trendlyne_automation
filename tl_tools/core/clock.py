"""Timezone-aware IST clock helpers with safe fallback when tzdata is absent."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    IST: timezone | ZoneInfo = ZoneInfo("Asia/Kolkata")
except (ZoneInfoNotFoundError, KeyError, ImportError):
    IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def now_ist() -> datetime:
    """Return the current timezone-aware datetime in IST (Asia/Kolkata)."""
    return datetime.now(tz=IST)


def today_ist() -> date:
    """Return the current calendar date in IST (Asia/Kolkata)."""
    return now_ist().date()
