"""Calendar / scheduling app: reservations, internal tasks and external
(catering/private-hire) events — the backend for Calendar.tsx / EventForm.tsx
/ Daydetailpanel_.tsx on the frontend, which right now hold everything in
local React state with no persistence at all.

Deliberately not named `calendar`: that would shadow Python's stdlib
`calendar` module (which Django itself imports in places, e.g. some admin
widgets), a classic source of confusing import errors. `restaurant_calendar`
avoids that while staying obviously discoverable.
"""

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class EventType(models.TextChoices):
    RESERVATION = "reservation", "Reservation"
    TASK = "task", "Task"
    EXTERNAL = "external", "External"


class EventCategory(models.TextChoices):
    """The color-coding shown on the calendar (CATEGORY_FC_COLORS /
    CATEGORY_DOT_COLORS on the frontend). Never set directly by a client —
    see services.derive_category. Kept as a real column (not just a
    @property) so month/week calendar queries can filter and color-sort
    without joining out to TaskDetail for every row."""

    SUCCESS = "Success", "Success"
    WARNING = "Warning", "Warning"
    DANGER = "Danger", "Danger"
    PRIMARY = "Primary", "Primary"


class Priority(models.TextChoices):
    LOW = "low", "Low"
    MEDIUM = "medium", "Medium"
    HIGH = "high", "High"


# Task priority -> calendar color. Reservations are always Danger and
# external events are always Primary — mirrors EventForm.tsx's getCategory().
PRIORITY_TO_CATEGORY = {
    Priority.HIGH: EventCategory.DANGER,
    Priority.MEDIUM: EventCategory.WARNING,
    Priority.LOW: EventCategory.SUCCESS,
}


class EventStatus(models.TextChoices):
    """Not on the frontend yet, but needed the moment a reservation can
    hard-block a table (see services.check_table_conflict): cancelling a
    reservation has to free the table without erasing the record, so this
    is a soft-cancel flag rather than a hard delete."""

    SCHEDULED = "scheduled", "Scheduled"
    CANCELLED = "cancelled", "Cancelled"
    COMPLETED = "completed", "Completed"


class RecurrenceFrequency(models.TextChoices):
    DAILY = "daily", "Daily"
    WEEKLY = "weekly", "Weekly"
    MONTHLY = "monthly", "Monthly"


WEEKDAY_CODES = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


class EventSeries(models.Model):
    """The recurrence rule behind a series of CalendarEvents (e.g. "restock
    walk-in fridge every Monday", "private tasting dinner monthly").
    Occurrences are materialized as ordinary CalendarEvent rows (see
    services.generate_occurrences) rather than expanded from the rule at
    read time — that keeps the calendar's date-range queries plain
    `WHERE start_date BETWEEN …` lookups with no recurrence math on every
    page load, and lets a single occurrence be edited or cancelled on its
    own (CalendarEvent.is_series_exception) the way any calendar app lets
    you move "just this one" meeting out of a recurring series.

    Exactly one of `ends_on` / `occurrence_count` should be set. Neither
    set means "repeats indefinitely", which relies on the rolling-horizon
    extension (services.extend_open_ended_series, run from the
    extend_calendar_events management command) to keep materializing new
    occurrences as time passes — see RECURRING_HORIZON in services.py.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="event_series", on_delete=models.CASCADE
    )
    frequency = models.CharField(max_length=10, choices=RecurrenceFrequency.choices)
    interval = models.PositiveSmallIntegerField(default=1)  # every N days/weeks/months
    # Comma-separated subset of WEEKDAY_CODES, only meaningful when
    # frequency == WEEKLY (e.g. "MON,WED,FRI"). Blank = same weekday as the
    # series' first occurrence.
    weekdays = models.CharField(max_length=27, blank=True, default="")
    ends_on = models.DateField(null=True, blank=True)
    occurrence_count = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def clean(self):
        if self.ends_on and self.occurrence_count:
            raise ValidationError("Set either an end date or a number of occurrences, not both.")
        if self.frequency == RecurrenceFrequency.WEEKLY and self.weekdays:
            codes = [c.strip().upper() for c in self.weekdays.split(",") if c.strip()]
            bad = [c for c in codes if c not in WEEKDAY_CODES]
            if bad:
                raise ValidationError({"weekdays": f"Unknown weekday code(s): {', '.join(bad)}"})


class CalendarEvent(models.Model):
    """One calendar entry — corresponds to `RestaurantEvent` on the
    frontend. Reservation/Task/External payloads live on their own
    OneToOne detail model below rather than as sparse columns here, the
    same way orders.Order keeps its lines on a separate OrderItem table."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="calendar_events", on_delete=models.CASCADE
    )
    event_type = models.CharField(max_length=12, choices=EventType.choices)
    # Auto-derived on every save — see services.derive_category. Never
    # accepted from a client, the same way billing.Bill.table_charge_amount
    # is always server-computed rather than client-supplied.
    category = models.CharField(max_length=10, choices=EventCategory.choices, editable=False)
    status = models.CharField(max_length=10, choices=EventStatus.choices, default=EventStatus.SCHEDULED)

    start_date = models.DateField()
    end_date = models.DateField()
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)

    series = models.ForeignKey(
        EventSeries, null=True, blank=True, related_name="occurrences", on_delete=models.SET_NULL
    )
    # True once this occurrence has been edited/cancelled independently of
    # its series — a "following"/"all" series edit skips exceptions that
    # were already pulled out individually.
    is_series_exception = models.BooleanField(default=False)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_date", "start_time"]
        indexes = [
            models.Index(fields=["restaurant", "start_date", "end_date"]),
            models.Index(fields=["restaurant", "event_type", "status"]),
        ]

    def __str__(self):
        return f"{self.get_event_type_display()} on {self.start_date}"

    def clean(self):
        if self.end_date < self.start_date:
            raise ValidationError({"end_date": "End date can't be before the start date."})
        if (
            self.start_time and self.end_time
            and self.start_date == self.end_date and self.end_time <= self.start_time
        ):
            raise ValidationError({"end_time": "End time must be after the start time."})


class ReservationDetail(models.Model):
    """Corresponds to `SeatReservation` in EventForm.tsx."""

    event = models.OneToOneField(CalendarEvent, related_name="reservation", on_delete=models.CASCADE)
    customer_name = models.CharField(max_length=150)
    contact_phone = models.CharField(max_length=30, blank=True, default="")
    party_size = models.PositiveIntegerField()
    # Nullable: a reservation can be taken before a table is assigned
    # ("TBD" on the frontend today). PROTECT so a table can't be deleted
    # out from under a still-open reservation's history.
    table = models.ForeignKey(
        "table_management.Table", null=True, blank=True, related_name="reservations", on_delete=models.PROTECT
    )
    # The cashier-facing time slot shown on DayDetailPanel. Treated as
    # authoritative by services.save_reservation, which keeps the parent
    # CalendarEvent.start_time in sync with it — the frontend currently
    # collects both independently (EventForm's own Start/End time row vs.
    # SeatReservation.timeSlot); the backend resolves that by always
    # deriving the event's start_time from this field for reservations.
    time_slot = models.TimeField()
    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["time_slot"]

    def __str__(self):
        return f"{self.customer_name} ({self.party_size})"


class TaskDetail(models.Model):
    """Corresponds to `InternalTask` in EventForm.tsx."""

    event = models.OneToOneField(CalendarEvent, related_name="task", on_delete=models.CASCADE)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    assigned_to = models.CharField(max_length=150, blank=True, default="")
    priority = models.CharField(max_length=6, choices=Priority.choices, default=Priority.MEDIUM)
    quantity = models.PositiveIntegerField(null=True, blank=True)
    unit = models.CharField(max_length=50, blank=True, default="")
    # Not on the frontend yet, but a task calendar with no way to mark a
    # task done doesn't stay useful for long — cheap to add now (one
    # boolean), easy to wire a checkbox to later. Doesn't affect anything
    # else here; drop it if you'd rather keep the model minimal for now.
    is_completed = models.BooleanField(default=False)

    def __str__(self):
        return self.title


class ExternalEventDetail(models.Model):
    """Corresponds to `ExternalEvent` in EventForm.tsx."""

    event = models.OneToOneField(CalendarEvent, related_name="external", on_delete=models.CASCADE)
    event_name = models.CharField(max_length=200)
    client_name = models.CharField(max_length=150)
    contact_phone = models.CharField(max_length=30, blank=True, default="")
    guest_count = models.PositiveIntegerField()
    venue = models.CharField(max_length=200, blank=True, default="")
    menu_notes = models.TextField(blank=True, default="")
    deposit_paid = models.BooleanField(default=False)

    def __str__(self):
        return self.event_name