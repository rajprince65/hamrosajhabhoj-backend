"""
Tunables, all overridable from Django settings.

Presence ("Online"/"Offline") and usage time are deliberately separate rules:

* PRESENCE_TIMEOUT  - Online while the latest heartbeat is newer than this (90 s).
* COUNT_GRACE       - how far past its last heartbeat a counted interval may reach
                      (30 s = one heartbeat). This is the documented cut-off rule
                      used whenever a session ends without a clean goodbye.
* SEGMENT_GAP       - heartbeats further apart than this (2 x interval = 60 s)
                      break the counted interval in two; the gap is not counted.
"""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings


def _seconds(name: str, default: int) -> timedelta:
    return timedelta(seconds=getattr(settings, name, default))


def heartbeat_interval() -> timedelta:
    return _seconds("USAGE_HEARTBEAT_INTERVAL_SECONDS", 30)


def presence_timeout() -> timedelta:
    return _seconds("USAGE_PRESENCE_TIMEOUT_SECONDS", 90)


def count_grace() -> timedelta:
    return _seconds("USAGE_COUNT_GRACE_SECONDS", 30)


def segment_gap() -> timedelta:
    return heartbeat_interval() * 2


def session_resume_window() -> timedelta:
    """A tab that was hidden/offline this long keeps its session row; beyond it
    the next heartbeat starts a fresh session."""
    return _seconds("USAGE_SESSION_RESUME_SECONDS", 1800)


def reporting_tz() -> ZoneInfo:
    return ZoneInfo(getattr(settings, "USAGE_REPORTING_TIMEZONE", "Asia/Kathmandu"))


def max_range_days() -> int:
    return getattr(settings, "USAGE_MAX_RANGE_DAYS", 92)


def max_page_size() -> int:
    return getattr(settings, "USAGE_MAX_PAGE_SIZE", 100)