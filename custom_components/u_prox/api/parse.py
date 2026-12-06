"""Tolerant conversion of values found in API answers."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from enum import IntEnum
import re
from typing import Any

_MS_DATE_RE = re.compile(r"Date\((-?\d+)(?:[+-]\d{4})?\)")


def as_int(value: Any, default: int = 0) -> int:
    """Return ``value`` as int, or ``default``."""
    try:
        return int(value)
    except TypeError, ValueError:
        return default


def as_str(value: Any) -> str:
    """Return ``value`` as a stripped string ('' for None)."""
    return "" if value is None else str(value).strip()


def as_enum[E: IntEnum](enum: type[E], value: Any, default: E) -> E:
    """Return ``value`` as a member of ``enum``, or ``default``."""
    try:
        return enum(int(value))
    except TypeError, ValueError:
        return default


def as_mapping(value: Any) -> Mapping[str, Any]:
    """Return ``value`` if it is a mapping (a nested object), else an empty one."""
    return value if isinstance(value, Mapping) else {}


def parse_ms_date(value: Any) -> datetime | None:
    """Parse WCF dates like ``/Date(1796568899000+0300)/``.

    The milliseconds are UTC; the optional offset only tells the server's zone.
    """
    if not isinstance(value, str):
        return None
    match = _MS_DATE_RE.search(value)
    if match is None:
        return None
    try:
        return datetime.fromtimestamp(int(match.group(1)) / 1000, tz=UTC)
    except OverflowError, OSError, ValueError:
        return None
