# src/attendance_system/leave/serializers.py
from rest_framework import serializers

from attendance_system.employees.models import Employee
from attendance_system.employees.serializers import EmployeeSerializer

from . import services
from .models import (
    CalendarEntry,
    LeaveDuration,
    LeavePolicy,
    LeaveRequest,
    LeaveType,
    PersonalLeaveInterval,
    WorkingDaysConfig,
)


def _format_date_label(value):
    """
    Renders a date the same way the frontend's `formatDateLabel`
    (lib/attendanceTime.ts) does via `toLocaleDateString('en-US', {month:
    'short', day: 'numeric', year: 'numeric'})` — e.g. "Aug 5, 2026", with
    no leading zero on the day. Python's strftime has no portable
    no-leading-zero directive (`%-d` is glibc-only, absent on Windows),
    so the zero is stripped manually to keep this working on any host OS.
    """
    if value is None:
        return None
    text = value.strftime("%b %d, %Y")
    month, day, rest = text.split(" ", 2)
    if day.startswith("0"):
        day = day[1:]
    return f"{month} {day} {rest}"


class LeavePolicySerializer(serializers.ModelSerializer):
    """Field-for-field match of the frontend's `LeavePolicy` type."""

    annualQuota = serializers.IntegerField(source="annual_quota")
    accrualType = serializers.ChoiceField(
        source="accrual_type", choices=LeavePolicy.AccrualType.choices
    )
    carryForwardLimit = serializers.IntegerField(
        source="carry_forward_limit", required=False, allow_null=True
    )
    carryForwardExpiryMonths = serializers.IntegerField(
        source="carry_forward_expiry_months", required=False, allow_null=True
    )
    requiresApproval = serializers.BooleanField(source="requires_approval")
    allowHalfDay = serializers.BooleanField(source="allow_half_day")
    genderRestriction = serializers.ChoiceField(
        source="gender_restriction",
        choices=LeavePolicy.GenderRestriction.choices,
        required=False,
        allow_null=True,
    )
    isActive = serializers.BooleanField(source="is_active")

    class Meta:
        model = LeavePolicy
        fields = [
            "id",
            "name",
            "color",
            "annualQuota",
            "accrualType",
            "carryForwardLimit",
            "carryForwardExpiryMonths",
            "requiresApproval",
            "allowHalfDay",
            "genderRestriction",
            "isActive",
        ]
        read_only_fields = ["id"]


class LeaveRequestSerializer(serializers.ModelSerializer):
    """
    Matches the frontend's `LeaveRequest` type for reads. `employee` comes
    back as a full nested object (as the type requires); write requests
    identify the employee via `employeeId` instead.

    NOTE on dates: LeaveRequestForm.tsx currently sends pre-formatted
    display strings (e.g. "Aug 25, 2026") since it only ever talks to
    in-memory mock state. This endpoint instead takes/returns real ISO
    dates via `startDateIso`/`endDateIso` (`totalDays` is computed
    server-side, not trusted from the client) — Phase 8 will update the
    form to match when it's wired to this API.
    """

    employee = EmployeeSerializer(read_only=True)
    employeeId = serializers.PrimaryKeyRelatedField(
        source="employee", queryset=Employee.objects.all(), write_only=True, required=False
    )
    leaveType = serializers.ChoiceField(source="leave_type", choices=LeaveType.choices)
    duration = serializers.ChoiceField(
        choices=LeaveDuration.choices, default=LeaveDuration.FULL_DAY, required=False
    )
    startDate = serializers.SerializerMethodField()
    startDateIso = serializers.DateField(source="start_date")
    endDate = serializers.SerializerMethodField()
    endDateIso = serializers.DateField(source="end_date", required=False)
    totalDays = serializers.DecimalField(
        source="total_days", max_digits=5, decimal_places=1, coerce_to_string=False, read_only=True
    )
    reason = serializers.CharField(required=False, allow_blank=True)
    status = serializers.CharField(read_only=True)
    appliedOn = serializers.SerializerMethodField()
    appliedOnIso = serializers.DateField(source="applied_on", format="%Y-%m-%d", read_only=True)
    decidedOn = serializers.DateField(
        source="decided_on", format="%Y-%m-%d", read_only=True, allow_null=True
    )
    decisionNote = serializers.CharField(source="decision_note", read_only=True)

    class Meta:
        model = LeaveRequest
        fields = [
            "id",
            "employee",
            "employeeId",
            "leaveType",
            "duration",
            "startDate",
            "startDateIso",
            "endDate",
            "endDateIso",
            "totalDays",
            "reason",
            "status",
            "appliedOn",
            "appliedOnIso",
            "decidedOn",
            "decisionNote",
        ]
        read_only_fields = ["id"]

    def get_startDate(self, obj):
        return _format_date_label(obj.start_date)

    def get_endDate(self, obj):
        return _format_date_label(obj.end_date)

    def get_appliedOn(self, obj):
        return _format_date_label(obj.applied_on)

    def validate(self, attrs):
        duration = attrs.get("duration", LeaveDuration.FULL_DAY)
        start = attrs.get("start_date")
        end = attrs.get("end_date")
        if duration != LeaveDuration.FULL_DAY:
            # Matches LeaveRequestForm.tsx: a half-day request is always a
            # single day, so any end date the client sent is ignored.
            attrs["end_date"] = start
        else:
            if not end:
                raise serializers.ValidationError(
                    {"endDateIso": "Required for a full-day leave request."}
                )
            if end < start:
                raise serializers.ValidationError(
                    {"endDateIso": "End date can't be before the start date."}
                )
        return attrs

    def create(self, validated_data):
        duration = validated_data.get("duration", LeaveDuration.FULL_DAY)
        validated_data["total_days"] = services.compute_total_days(
            validated_data["start_date"], validated_data["end_date"], duration
        )
        return super().create(validated_data)


class CalendarEntrySerializer(serializers.ModelSerializer):
    """Field-for-field match of the frontend's `CalendarEntry` type."""

    date = serializers.DateField(format="%Y-%m-%d")
    type = serializers.ChoiceField(choices=CalendarEntry.EntryType.choices)
    recurringYearly = serializers.BooleanField(
        source="recurring_yearly", required=False, default=False
    )
    description = serializers.CharField(required=False, allow_blank=True)

    class Meta:
        model = CalendarEntry
        fields = ["id", "title", "date", "type", "recurringYearly", "description"]
        read_only_fields = ["id"]


class WorkingDaysConfigSerializer(serializers.ModelSerializer):
    """Field-for-field match of the frontend's `WorkingDaysConfig` type."""

    workingWeekdays = serializers.ListField(
        source="working_weekdays",
        child=serializers.IntegerField(min_value=0, max_value=6),
    )

    class Meta:
        model = WorkingDaysConfig
        fields = ["workingWeekdays"]


class PersonalLeaveIntervalSerializer(serializers.ModelSerializer):
    """Serializer for PersonalLeaveInterval (Item 4)."""

    startDatetime = serializers.DateTimeField(source="start_datetime", format="%Y-%m-%dT%H:%M:%SZ")
    endDatetime = serializers.DateTimeField(source="end_datetime", format="%Y-%m-%dT%H:%M:%SZ")

    class Meta:
        model = PersonalLeaveInterval
        fields = [
            "id",
            "employee",
            "date",
            "startDatetime",
            "endDatetime",
            "reason",
            "status",
        ]
        read_only_fields = ["id"]
