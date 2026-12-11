"""All business logic for restaurant_calendar — mirrors the shape of
billing.services: a CalendarError hierarchy views translate into
{detail, code}, one place each kind of save happens, and recurrence handled
entirely here rather than smeared across serializers/views."""

from __future__ import annotations

import calendar as _stdlib_calendar  # only for monthrange() — see _advance()
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db import transaction

from table_management.models import Table

from .models import (
    WEEKDAY_CODES,
    CalendarEvent,
    EventSeries,
    EventStatus,
    EventType,
    ExternalEventDetail,
    Priority,
    PRIORITY_TO_CATEGORY,
    RecurrenceFrequency,
    ReservationDetail,
    TaskDetail,
)

# How long a reservation with no explicit end time is assumed to occupy its
# table for, purely for conflict checking (see check_table_conflict). Does
# not affect what's stored or shown anywhere.
DEFAULT_RESERVATION_DURATION = timedelta(minutes=90)

# How far ahead an open-ended ("repeats forever") series is kept
# materialized. extend_open_ended_series (run from the management command)
# pushes this window forward as time passes — the same rolling-window
# approach most calendar apps use rather than storing years of rows upfront.
RECURRING_HORIZON = timedelta(days=60)

# Hard ceiling per generate_occurrences() call so a bad rule (daily, no end
# date, no horizon passed in) can't produce years of rows in one request.
MAX_MATERIALIZED_OCCURRENCES = 365


class CalendarError(Exception):
    def __init__(self, message: str, *, code: str = "calendar_error", status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class TableConflictError(CalendarError):
    def __init__(self, message: str, conflicting_event: CalendarEvent):
        super().__init__(message, code="table_conflict", status_code=409)
        self.conflicting_event = conflicting_event


def derive_category(event_type: str, priority: str | None = None) -> str:
    """Mirrors EventForm.tsx's getCategory(): reservation -> Danger,
    external -> Primary, task -> priority-derived. Never accepted from the
    client — recomputed here on every save so category can't drift from
    type/priority (e.g. a task's priority changing without its color
    following it)."""
    if event_type == EventType.RESERVATION:
        return "Danger"
    if event_type == EventType.EXTERNAL:
        return "Primary"
    return PRIORITY_TO_CATEGORY.get(priority or Priority.MEDIUM, "Warning")


def _effective_end(start: time, end: time | None) -> time:
    if end:
        return end
    return (datetime.combine(date.today(), start) + DEFAULT_RESERVATION_DURATION).time()


def check_table_conflict(
    *, table: Table, start_date: date, end_date: date, start_time: time, end_time: time | None,
    exclude_event_id=None,
) -> None:
    """Raises TableConflictError if `table` is already booked by another
    live (not cancelled) reservation whose date range and time window
    overlap the one being saved. Must be called with `table` already
    locked (select_for_update) inside the same transaction as the write —
    see save_reservation — so two concurrent bookings for the same table
    can't both pass the check, the same select_for_update pattern
    billing.services.next_bill_no uses for bill numbers."""
    end_time = _effective_end(start_time, end_time)
    qs = ReservationDetail.objects.select_related("event").filter(
        table=table,
        event__status=EventStatus.SCHEDULED,
        event__start_date__lte=end_date,
        event__end_date__gte=start_date,
    )
    if exclude_event_id:
        qs = qs.exclude(event_id=exclude_event_id)

    for existing in qs:
        ex_start = existing.time_slot
        ex_end = _effective_end(ex_start, existing.event.end_time)
        if ex_start < end_time and ex_end > start_time:
            raise TableConflictError(
                f"Table {table.name} is already booked for {existing.customer_name} at "
                f"{ex_start.strftime('%H:%M')} on {existing.event.start_date}.",
                conflicting_event=existing.event,
            )


@transaction.atomic
def save_reservation(event: CalendarEvent, detail_data: dict, *, table: Table | None) -> ReservationDetail:
    """Creates/updates a reservation's detail row: keeps the parent event's
    start_time in sync with the reservation's own time_slot (see
    ReservationDetail.time_slot's docstring) and enforces the table
    double-booking rule before anything is written. Locks the table row
    first so two overlapping bookings racing each other can't both pass
    the conflict check."""
    time_slot = detail_data["time_slot"]

    if table is not None:
        table = Table.objects.select_for_update().get(pk=table.pk)
        check_table_conflict(
            table=table, start_date=event.start_date, end_date=event.end_date,
            start_time=time_slot, end_time=event.end_time, exclude_event_id=event.id,
        )

    if not event.start_time:
        event.start_time = time_slot
        event.save(update_fields=["start_time"])

    detail, _ = ReservationDetail.objects.update_or_create(
        event=event, defaults={**detail_data, "table": table},
    )
    return detail


# ─── Recurrence ─────────────────────────────────────────────────────────────


def _advance(d: date, frequency: str, interval: int) -> date:
    if frequency == RecurrenceFrequency.DAILY:
        return d + timedelta(days=interval)
    if frequency == RecurrenceFrequency.WEEKLY:
        return d + timedelta(weeks=interval)
    # MONTHLY — same day-of-month N months later, clamped to the target
    # month's actual length (the 31st rolls back to the 28th/30th in a
    # shorter month rather than overflowing into the month after).
    month_index = d.month - 1 + interval
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, _stdlib_calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _iter_series_dates(series: EventSeries, first_start: date, limit: int):
    codes = [c.strip().upper() for c in series.weekdays.split(",") if c.strip()]
    weekday_targets = sorted({WEEKDAY_CODES.index(c) for c in codes}) if codes else [first_start.weekday()]

    produced = 0
    if series.frequency == RecurrenceFrequency.WEEKLY:
        week_start = first_start - timedelta(days=first_start.weekday())
        while produced < limit:
            for offset in weekday_targets:
                candidate = week_start + timedelta(days=offset)
                if candidate < first_start:
                    continue
                if series.ends_on and candidate > series.ends_on:
                    return
                yield candidate
                produced += 1
                if series.occurrence_count and produced >= series.occurrence_count:
                    return
                if produced >= limit:
                    return
            week_start = _advance(week_start, RecurrenceFrequency.WEEKLY, series.interval)
    else:
        cursor = first_start
        while produced < limit:
            if series.ends_on and cursor > series.ends_on:
                return
            yield cursor
            produced += 1
            if series.occurrence_count and produced >= series.occurrence_count:
                return
            cursor = _advance(cursor, series.frequency, series.interval)


@dataclass
class OccurrenceTemplate:
    """The per-occurrence payload used to materialize a series — the same
    shape a single-event create already builds."""

    event_type: str
    start_time: time | None
    end_time: time | None
    duration_days: int  # end_date - start_date, held constant across occurrences
    reservation: dict | None = None
    task: dict | None = None
    external: dict | None = None
    table: Table | None = None


def generate_occurrences(
    series: EventSeries, template: OccurrenceTemplate, first_start: date, *, created_by=None,
    horizon: date | None = None,
) -> list[CalendarEvent]:
    """Materializes CalendarEvent (+ detail) rows for `series`, starting at
    `first_start`, up to whichever comes first: series.ends_on,
    series.occurrence_count, `horizon`, or MAX_MATERIALIZED_OCCURRENCES —
    see the module docstring on EventSeries for why occurrences are
    pre-generated rather than expanded from the rule at read time."""
    limit = series.occurrence_count or MAX_MATERIALIZED_OCCURRENCES
    created: list[CalendarEvent] = []
    for occ_date in _iter_series_dates(series, first_start, limit):
        if horizon and occ_date > horizon:
            break
        event = CalendarEvent.objects.create(
            restaurant=series.restaurant,
            event_type=template.event_type,
            category=derive_category(
                template.event_type, (template.task or {}).get("priority") if template.task else None
            ),
            start_date=occ_date,
            end_date=occ_date + timedelta(days=template.duration_days),
            start_time=template.start_time,
            end_time=template.end_time,
            series=series,
            created_by=created_by,
        )
        if template.event_type == EventType.RESERVATION and template.reservation:
            save_reservation(event, template.reservation, table=template.table)
        elif template.event_type == EventType.TASK and template.task:
            TaskDetail.objects.create(event=event, **template.task)
        elif template.event_type == EventType.EXTERNAL and template.external:
            ExternalEventDetail.objects.create(event=event, **template.external)
        created.append(event)
    return created


def extend_open_ended_series(today: date | None = None) -> int:
    """Pushes every open-ended series' materialized window forward by
    RECURRING_HORIZON. Meant to run daily (see the extend_calendar_events
    management command — wire it to cron or Celery beat)."""
    today = today or date.today()
    horizon = today + RECURRING_HORIZON
    extended = 0
    for series in EventSeries.objects.filter(ends_on__isnull=True, occurrence_count__isnull=True):
        last = series.occurrences.order_by("-start_date").first()
        if not last or last.start_date >= horizon:
            continue
        template = _template_from_event(last)
        next_start = _advance(last.start_date, series.frequency, series.interval)
        generate_occurrences(series, template, next_start, horizon=horizon)
        extended += 1
    return extended


def _template_from_event(event: CalendarEvent) -> OccurrenceTemplate:
    reservation = task = external = None
    table = None
    if hasattr(event, "reservation"):
        r = event.reservation
        reservation = {
            "customer_name": r.customer_name, "contact_phone": r.contact_phone,
            "party_size": r.party_size, "time_slot": r.time_slot, "notes": r.notes,
        }
        table = r.table
    if hasattr(event, "task"):
        t = event.task
        task = {
            "title": t.title, "description": t.description, "assigned_to": t.assigned_to,
            "priority": t.priority, "quantity": t.quantity, "unit": t.unit,
        }
    if hasattr(event, "external"):
        x = event.external
        external = {
            "event_name": x.event_name, "client_name": x.client_name, "contact_phone": x.contact_phone,
            "guest_count": x.guest_count, "venue": x.venue, "menu_notes": x.menu_notes,
            "deposit_paid": x.deposit_paid,
        }
    return OccurrenceTemplate(
        event_type=event.event_type, start_time=event.start_time, end_time=event.end_time,
        duration_days=(event.end_date - event.start_date).days,
        reservation=reservation, task=task, external=external, table=table,
    )


# ─── Series-scoped edit / delete ───────────────────────────────────────────


@transaction.atomic
def delete_event(event: CalendarEvent, *, scope: str = "only") -> None:
    """scope="only" deletes just this occurrence. scope="following" deletes
    this and every later occurrence in its series. scope="all" deletes the
    whole series (every occurrence, past and future). A non-recurring
    event always behaves like scope="only" regardless of what's passed."""
    if scope == "only" or not event.series_id:
        event.delete()
        return
    if scope == "following":
        CalendarEvent.objects.filter(series=event.series, start_date__gte=event.start_date).delete()
        return
    if scope == "all":
        series = event.series
        series.occurrences.all().delete()
        series.delete()
        return
    raise CalendarError(f"Unknown scope '{scope}'.", code="invalid_scope")