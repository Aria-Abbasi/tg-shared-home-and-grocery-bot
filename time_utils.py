"""UTC time helpers shared by stores, handlers, and the scheduler."""

from __future__ import annotations

from datetime import UTC, date, datetime


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_iso(value: datetime) -> str:
    """Serialize an aware datetime as an ISO-8601 UTC string."""

    return ensure_utc(value).isoformat(timespec="seconds")


def from_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return ensure_utc(parsed)


def to_day(value: date) -> str:
    return value.isoformat()


def days_between(first: date, second: date) -> int:
    return (first - second).days


def human_day(value: date, today: date) -> str:
    """Render a date relative to today, falling back to an ISO date when distant."""

    delta = days_between(value, today)
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    if delta == -1:
        return "yesterday"
    if 1 < delta <= 14:
        return f"in {delta} days"
    if -14 <= delta < -1:
        return f"{-delta} days ago"
    return value.isoformat()
