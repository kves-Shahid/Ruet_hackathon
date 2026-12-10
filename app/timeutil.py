"""Timestamp helpers. Event time (``ts``) drives every window; Dhaka is UTC+06:00."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

DHAKA = timezone(timedelta(hours=6))
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_ts(value: object) -> datetime | None:
    """Parse a whole-second ISO timestamp with an explicit offset; None if malformed."""
    if not isinstance(value, str) or not _TS_RE.match(value):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def parse_date(value: object) -> date | None:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def epoch(value: str) -> int:
    """Seconds since epoch for a timestamp already validated by ``parse_ts``."""
    return int(parse_ts(value).timestamp())  # type: ignore[union-attr]


def dhaka(value: str) -> datetime:
    return parse_ts(value).astimezone(DHAKA)  # type: ignore[union-attr]


def dhaka_hour_key(value: str) -> str:
    """Identifies the Dhaka clock hour an event happened in (hold capacity bucket)."""
    return dhaka(value).strftime("%Y-%m-%dT%H")
