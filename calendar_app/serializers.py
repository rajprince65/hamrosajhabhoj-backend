from rest_framework import serializers

from table_management.models import Table

from .models import (
    CalendarEvent,
    EventType,
    ExternalEventDetail,
    Priority,
    RecurrenceFrequency,
    ReservationDetail,
    TaskDetail,
)


# ─── Nested read-only summaries ─────────────────────────────────────────────


class TableSummarySerializer(serializers.ModelSerializer):
    """Minimal read-only shape for a table nested inside a reservation —
    just enough for the calendar UI to show which table/floor a
    reservation sits on without a second round trip."""

    floorName = serializers.CharField(source="floor.name", read_only=True)

    class Meta:
        model = Table
        fields = ["id", "name", "floorName"]


# ─── Detail serializers (double as input + output) ─────────────────────────


class ReservationSerializer(serializers.ModelSerializer):
    customerName = serializers.CharField(source="customer_name")
    contactPhone = serializers.CharField(source="contact_phone", required=False, allow_blank=True, default="")
    partySize = serializers.IntegerField(source="party_size", min_value=1)
    # Input: pass tableId (or null to leave unassigned / "TBD"). Output:
    # the nested `table` summary is populated instead — see to_representation.
    tableId = serializers.PrimaryKeyRelatedField(
        source="table", queryset=Table.objects.all(), required=False, allow_null=True
    )
    table = TableSummarySerializer(read_only=True)
    timeSlot = serializers.TimeField(source="time_slot")
    notes = serializers.CharField(required=False, allow_blank=True, default="")

    class Meta:
        model = ReservationDetail
        fields = ["customerName", "contactPhone", "partySize", "tableId", "table", "timeSlot", "notes"]

    def to_internal_value(self, data):
        attrs = super().to_internal_value(data)
        # `table` (the PrimaryKeyRelatedField's source) is what services.
        # save_reservation expects to pop off and pass separately.
        return attrs


class TaskSerializer(serializers.ModelSerializer):
    taskTitle = serializers.CharField(source="title")
    description = serializers.CharField(required=False, allow_blank=True, default="")
    assignedTo = serializers.CharField(source="assigned_to", required=False, allow_blank=True, default="")
    priority = serializers.ChoiceField(choices=Priority.choices, default=Priority.MEDIUM)
    quantity = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    unit = serializers.CharField(required=False, allow_blank=True, default="")
    isCompleted = serializers.BooleanField(source="is_completed", required=False, default=False)

    class Meta:
        model = TaskDetail
        fields = ["taskTitle", "description", "assignedTo", "priority", "quantity", "unit", "isCompleted"]


class ExternalEventSerializer(serializers.ModelSerializer):
    eventName = serializers.CharField(source="event_name")
    clientName = serializers.CharField(source="client_name")
    contactPhone = serializers.CharField(source="contact_phone", required=False, allow_blank=True, default="")
    guestCount = serializers.IntegerField(source="guest_count", min_value=1)
    venue = serializers.CharField(required=False, allow_blank=True, default="")
    menuNotes = serializers.CharField(source="menu_notes", required=False, allow_blank=True, default="")
    depositPaid = serializers.BooleanField(source="deposit_paid", required=False, default=False)

    class Meta:
        model = ExternalEventDetail
        fields = ["eventName", "clientName", "contactPhone", "guestCount", "venue", "menuNotes", "depositPaid"]


# ─── Recurrence (input-only) ────────────────────────────────────────────────


class RecurrenceSerializer(serializers.Serializer):
    """The optional `recurrence` block on create. Mirrors EventSeries."""

    frequency = serializers.ChoiceField(choices=RecurrenceFrequency.choices)
    interval = serializers.IntegerField(min_value=1, default=1)
    weekdays = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    endsOn = serializers.DateField(source="ends_on", required=False, allow_null=True, default=None)
    occurrenceCount = serializers.IntegerField(
        source="occurrence_count", required=False, allow_null=True, min_value=1, default=None
    )

    def validate(self, attrs):
        if attrs.get("ends_on") and attrs.get("occurrence_count"):
            raise serializers.ValidationError("Set either endsOn or occurrenceCount, not both.")
        weekdays = attrs.get("weekdays") or []
        attrs["weekdays"] = ",".join(w.strip().upper() for w in weekdays)
        return attrs


# ─── Output ─────────────────────────────────────────────────────────────────


class CalendarEventSerializer(serializers.ModelSerializer):
    """Output shape — matches `RestaurantEvent` on the frontend field for
    field, plus a few extras (status, series info) the frontend doesn't
    use yet but can adopt incrementally without breaking anything."""

    type = serializers.CharField(source="event_type")
    startDate = serializers.DateField(source="start_date")
    endDate = serializers.DateField(source="end_date")
    startTime = serializers.TimeField(source="start_time", allow_null=True)
    endTime = serializers.TimeField(source="end_time", allow_null=True)
    seriesId = serializers.PrimaryKeyRelatedField(source="series", read_only=True)
    isRecurring = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)

    reservation = ReservationSerializer(read_only=True)
    task = TaskSerializer(read_only=True)
    external = ExternalEventSerializer(read_only=True)

    class Meta:
        model = CalendarEvent
        fields = [
            "id", "type", "category", "status", "startDate", "endDate", "startTime", "endTime",
            "seriesId", "isRecurring", "createdAt", "reservation", "task", "external",
        ]
        read_only_fields = ["id", "category"]

    def get_isRecurring(self, obj) -> bool:
        return obj.series_id is not None


# ─── Input ──────────────────────────────────────────────────────────────────


class EventInputSerializer(serializers.Serializer):
    """POST /calendar/events/ and PATCH /calendar/events/{id}/ body. Exactly
    one of reservation/task/external must be present, matching `type`.
    `category` and all series bookkeeping are always server-decided — see
    services.derive_category and CalendarEvent.category's docstring."""

    type = serializers.ChoiceField(choices=EventType.choices)
    startDate = serializers.DateField(source="start_date")
    endDate = serializers.DateField(source="end_date", required=False)
    startTime = serializers.TimeField(source="start_time", required=False, allow_null=True, default=None)
    endTime = serializers.TimeField(source="end_time", required=False, allow_null=True, default=None)

    reservation = ReservationSerializer(required=False)
    task = TaskSerializer(required=False)
    external = ExternalEventSerializer(required=False)

    # Create-only: set to materialize a recurring series instead of one event.
    recurrence = RecurrenceSerializer(required=False, allow_null=True, default=None)

    def validate(self, attrs):
        attrs.setdefault("end_date", attrs["start_date"])
        payload_key = attrs["type"]
        if payload_key not in attrs:
            raise serializers.ValidationError({payload_key: "This field is required for this event type."})
        return attrs


class BulkTaskInputSerializer(serializers.Serializer):
    """POST /calendar/events/bulk-tasks/ — mirrors EventForm.tsx's
    onSaveMultiple: several tasks sharing one date/time row, each with its
    own priority (and therefore its own derived category)."""

    startDate = serializers.DateField(source="start_date")
    endDate = serializers.DateField(source="end_date", required=False)
    startTime = serializers.TimeField(source="start_time", required=False, allow_null=True, default=None)
    endTime = serializers.TimeField(source="end_time", required=False, allow_null=True, default=None)
    tasks = TaskSerializer(many=True)

    def validate(self, attrs):
        attrs.setdefault("end_date", attrs["start_date"])
        if not attrs["tasks"]:
            raise serializers.ValidationError({"tasks": "At least one task is required."})
        return attrs