"""
Heartbeat recording, session ending and usage calculation (restaurant edition).

Presence vs usage (kept separate on purpose)
--------------------------------------------
* PRESENCE: a user is Online when one of their open sessions has a heartbeat
  newer than USAGE_PRESENCE_TIMEOUT (90 s). Derived from timestamps at read time.
* USAGE: only *visible* time counts. Each visible stretch is a UsageSegment.
  A segment ends when the tab is hidden, the session ends, or heartbeats stop.
  Cut-off rule: a segment never extends more than USAGE_COUNT_GRACE (30 s, one
  heartbeat) past its last valid heartbeat.

Usage calculation
-----------------
Every segment contributes one interval:

    start = max(started_at, range_start)
    end   = min(ended_at or +inf,
                last_seen_at + grace,   # the cut-off rule
                now,                    # never count the future
                range_end)

* Individual user usage = length of the UNION of that user's intervals
  (two open tabs of the same person are not double counted).
* Restaurant usage      = length of the UNION of all its users' intervals.
* Total individual      = sum of the per-user values.

The unions are computed inside PostgreSQL (window-function "gaps and islands"),
so one row per restaurant/user comes back - never the history.

This is an estimate of app usage, not proof of attention: browser lifecycle
events can be missed, and sendBeacon() cannot guarantee delivery.
"""
import hashlib
import hmac
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.utils import timezone

from accounts.services.rbac import get_restaurant_for_user

from . import conf
from .models import UsageSegment, UsageSession


# --------------------------------------------------------------------------
# Identity helpers
# --------------------------------------------------------------------------

def resolve_usage_restaurant(user, restaurant=None):
    """
    The restaurant a heartbeat counts towards: the user's active restaurant
    (RBAC-resolved, since a user may have several memberships).

    Platform superusers are never tracked - they are SaaS operators, not
    restaurant staff, and would otherwise pollute the numbers they are reading.
    """
    if not user or not user.is_authenticated:
        return None
    if user.is_superuser or getattr(user, "is_platform_superuser", False):
        return None
    restaurant = restaurant or get_restaurant_for_user(user)
    if restaurant is None or not restaurant.is_active:
        return None
    return restaurant


def end_token_for(user_id, tracking_id) -> str:
    """
    Stateless proof that the caller is the owner of this tab's session.

    navigator.sendBeacon() cannot send an Authorization header, so the
    "session ended" notification is authenticated by this HMAC instead. It is
    handed to the browser in every heartbeat response, bound to (user, tab),
    can only end that one session, and nothing is stored for it.
    """
    msg = f"usage-end:{user_id}:{tracking_id}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), msg, hashlib.sha256).hexdigest()


def online_since(now=None) -> datetime:
    """Sessions with last_seen_at strictly after this are Online."""
    return (now or timezone.now()) - conf.presence_timeout()


# --------------------------------------------------------------------------
# Closing helpers
# --------------------------------------------------------------------------

def _close_segment(segment: UsageSegment, ended_at: datetime) -> None:
    # Never past the cut-off, never before it began.
    ended_at = min(ended_at, segment.last_seen_at + conf.count_grace())
    segment.ended_at = max(ended_at, segment.started_at)
    segment.save(update_fields=["ended_at"])


def _close_session(session: UsageSession, ended_at: datetime) -> None:
    for segment in session.segments.filter(ended_at__isnull=True):
        _close_segment(segment, ended_at)
    session.ended_at = max(ended_at, session.started_at)
    session.save(update_fields=["ended_at"])


def _advance_segment(segment: UsageSegment, now: datetime) -> bool:
    """Extend the open segment to `now`. If heartbeats broke for longer than the
    allowed gap, close it at its cut-off instead and return False."""
    if now - segment.last_seen_at > conf.segment_gap():
        _close_segment(segment, segment.last_seen_at + conf.count_grace())
        return False
    if now > segment.last_seen_at:  # only ever forwards: duplicates / reordering are harmless
        segment.last_seen_at = now
        segment.save(update_fields=["last_seen_at"])
    return True


def _close_stale_sessions(user, now: datetime) -> None:
    """
    Housekeeping without a worker: when a user opens a new session, tidy that
    user's old open rows whose tab is long gone (e.g. a lost close beacon).
    Counting never depended on this - segments are capped by the cut-off rule.
    """
    cutoff = now - conf.session_resume_window()
    grace = conf.count_grace()
    UsageSegment.objects.filter(user=user, ended_at__isnull=True, last_seen_at__lt=cutoff).update(
        ended_at=F("last_seen_at") + grace
    )
    UsageSession.objects.filter(user=user, ended_at__isnull=True, last_seen_at__lt=cutoff).update(
        ended_at=F("last_seen_at") + grace
    )


# --------------------------------------------------------------------------
# Heartbeat
# --------------------------------------------------------------------------

def record_heartbeat(user, tracking_id, visible=True, restaurant=None, now=None):
    """
    Create or extend the user's session for this tab.

    visible=True  -> the tab is visible: open/extend a countable segment.
    visible=False -> the tab was just hidden: close the countable segment now
                     (the session itself stays open; presence times out on its own).

    `restaurant` is the request's resolved tenant (request.restaurant) if the
    project's middleware sets one; otherwise it is resolved from the user.

    Returns a dict, or None when the user is not trackable (platform superuser /
    no active restaurant).
    """
    restaurant = resolve_usage_restaurant(user, restaurant)
    if restaurant is None:
        return None

    now = now or timezone.now()
    token = end_token_for(user.id, tracking_id)

    # Two requests racing to create the same open session: the partial unique
    # constraint makes the loser raise IntegrityError; it retries and finds the
    # winner's row.
    for attempt in range(3):
        try:
            with transaction.atomic():
                session = (
                    UsageSession.objects.select_for_update()
                    .filter(user=user, tracking_id=tracking_id, ended_at__isnull=True)
                    .first()
                )
                if session is not None and (
                    session.restaurant_id != restaurant.id
                    or now - session.last_seen_at > conf.session_resume_window()
                ):
                    # The user switched restaurant, or this tab has been gone for
                    # so long that a returning heartbeat is a new visit.
                    _close_session(session, session.last_seen_at + conf.count_grace())
                    session = None

                if session is None:
                    if not visible:
                        # Nothing to pause. Don't create a session just to say goodbye.
                        return _reply(None, "paused", token)
                    _close_stale_sessions(user, now)
                    session = UsageSession.objects.create(
                        restaurant=restaurant,
                        user=user,
                        tracking_id=tracking_id,
                        started_at=now,
                        last_seen_at=now,
                    )

                segment = session.segments.filter(ended_at__isnull=True).first()
                if visible:
                    if segment is not None and not _advance_segment(segment, now):
                        segment = None
                    if segment is None:
                        UsageSegment.objects.create(
                            session=session, restaurant=restaurant, user=user,
                            started_at=now, last_seen_at=now,
                        )
                elif segment is not None and _advance_segment(segment, now):
                    # Pause: the user was here until this beat, not a second longer.
                    _close_segment(segment, segment.last_seen_at)

                if now > session.last_seen_at:
                    session.last_seen_at = now
                    session.save(update_fields=["last_seen_at"])
            break
        except IntegrityError:
            if attempt == 2:
                raise

    return _reply(session, "online" if visible else "paused", token)


def _reply(session, status, token):
    return {
        "tracked": True,
        "status": status,
        "session_id": session.id if session else None,
        "started_at": session.started_at if session else None,
        "last_seen_at": session.last_seen_at if session else None,
        "end_token": token,
        "heartbeat_interval_seconds": int(conf.heartbeat_interval().total_seconds()),
        "presence_timeout_seconds": int(conf.presence_timeout().total_seconds()),
    }


# --------------------------------------------------------------------------
# Ending sessions
# --------------------------------------------------------------------------

def end_session(tracking_id, token, now=None) -> bool:
    """
    Best-effort goodbye from the browser (pagehide / logout). Returns True if a
    session was ended. Correctness never depends on this: if it is lost, the
    user simply turns Offline after the presence timeout and counting stops at
    the cut-off.
    """
    now = now or timezone.now()
    with transaction.atomic():
        sessions = UsageSession.objects.select_for_update().filter(
            tracking_id=tracking_id, ended_at__isnull=True
        )
        for session in sessions:
            if hmac.compare_digest(end_token_for(session.user_id, tracking_id), token or ""):
                _close_session(session, now)
                return True
    return False


def end_open_sessions_for_user(user, now=None) -> int:
    """
    End every open session of a user immediately. Call this from a server-side
    logout / token-revocation view if you add one (the current JWT login has no
    server logout, so the frontend ends its own session before clearing tokens).
    """
    now = now or timezone.now()
    count = 0
    with transaction.atomic():
        for session in UsageSession.objects.select_for_update().filter(user=user, ended_at__isnull=True):
            _close_session(session, now)
            count += 1
    return count


# --------------------------------------------------------------------------
# Date range
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class UsageRange:
    start_date: date
    end_date: date  # inclusive calendar date
    start: datetime  # inclusive, tz-aware
    end: datetime  # exclusive, tz-aware


def build_range(start_date: date, end_date: date) -> UsageRange:
    """Inclusive calendar dates in the reporting timezone -> [start, end)."""
    tz = conf.reporting_tz()
    return UsageRange(
        start_date=start_date,
        end_date=end_date,
        start=datetime.combine(start_date, time.min, tzinfo=tz),
        end=datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=tz),
    )


def today_in_reporting_tz(now=None) -> date:
    return (now or timezone.now()).astimezone(conf.reporting_tz()).date()


# --------------------------------------------------------------------------
# Usage calculation (PostgreSQL)
# --------------------------------------------------------------------------

_UNION_SQL = """
WITH iv AS (
    SELECT {keys},
           GREATEST(started_at, %(start)s) AS s,
           LEAST(
               COALESCE(ended_at, last_seen_at + %(grace)s),
               last_seen_at + %(grace)s,
               %(now)s,
               %(end)s
           ) AS e
    FROM {table}
    WHERE started_at < %(end)s
      AND last_seen_at > %(start)s - %(grace)s
      {restaurant_filter}
),
valid AS (
    SELECT * FROM iv WHERE e > s
),
marked AS (
    SELECT *,
           MAX(e) OVER (
               PARTITION BY {keys} ORDER BY s, e
               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
           ) AS prev_e
    FROM valid
),
grouped AS (
    SELECT *,
           SUM(CASE WHEN prev_e IS NULL OR s > prev_e THEN 1 ELSE 0 END) OVER (
               PARTITION BY {keys} ORDER BY s, e
               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
           ) AS island
    FROM marked
),
islands AS (
    SELECT {keys}, island, MIN(s) AS island_start, MAX(e) AS island_end
    FROM grouped
    GROUP BY {keys}, island
)
SELECT {keys},
       SUM(EXTRACT(EPOCH FROM (island_end - island_start)))::float8 AS seconds
FROM islands
GROUP BY {keys}
"""


def usage_seconds(rng: UsageRange, *, by_user: bool = False, restaurant_ids=None, now=None):
    """
    Seconds of counted usage inside `rng`, with overlapping intervals merged.

    by_user=False -> {restaurant_id: seconds}            (union per restaurant)
    by_user=True  -> {(restaurant_id, user_id): seconds} (union per user)

    `restaurant_ids` restricts the calculation (None = all restaurants).
    """
    keys = "restaurant_id, user_id" if by_user else "restaurant_id"
    restaurant_filter = ""
    params = {
        "start": rng.start,
        "end": rng.end,
        "now": now or timezone.now(),
        "grace": conf.count_grace(),
    }
    if restaurant_ids is not None:
        restaurant_ids = list(restaurant_ids)
        if not restaurant_ids:
            return {}
        restaurant_filter = "AND restaurant_id = ANY(%(restaurant_ids)s)"
        params["restaurant_ids"] = restaurant_ids

    sql = _UNION_SQL.format(
        keys=keys,
        table=connection.ops.quote_name(UsageSegment._meta.db_table),
        restaurant_filter=restaurant_filter,
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        rows = cursor.fetchall()

    if by_user:
        return {(r, u): int(round(sec)) for r, u, sec in rows}
    return {r: int(round(sec)) for r, sec in rows}