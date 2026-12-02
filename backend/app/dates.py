"""Household calendar date, independent of the cloud server's UTC clock."""
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def default_timezone() -> str:
    return os.environ.get("FF_TIMEZONE", "America/New_York" if os.environ.get("FF_MODE") == "hosted" else "")


def validate_timezone(name: str) -> str:
    try:
        return ZoneInfo(name).key
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError("Choose a valid household time zone") from None


def household_today(name: str | None = None) -> date:
    name = default_timezone() if name is None else name
    return datetime.now(ZoneInfo(name)).date() if name else date.today()


def household_date_at(stamp: datetime, name: str | None = None) -> date:
    """Convert an aware timestamp using the same calendar as household_today."""
    name = default_timezone() if name is None else name
    return stamp.astimezone(ZoneInfo(name)).date() if name else stamp.astimezone().date()
