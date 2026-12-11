# src/attendance_system/attendance/serializers.py
from rest_framework import serializers

from attendance_system.employees.models import Employee

from . import services


class EmployeeMiniSerializer(serializers.ModelSerializer):
    """
    Matches the frontend's lean `Employee` type (types/attendance.types.ts)
    — deliberately fewer fields than employees.EmployeeSerializer's
    `EmployeeProfile`, since that's all AttendanceRecord.employee needs.
    """

    class Meta:
        model = Employee
        fields = ["id", "name", "initials", "department", "shift"]


class AttendanceSessionSerializer(serializers.Serializer):
    """Matches the frontend's `AttendanceSession` type, with full session timeline tracking."""

    id = serializers.CharField(read_only=True)
    checkIn = serializers.SerializerMethodField()
    checkOut = serializers.SerializerMethodField()
    checkInTime = serializers.DateTimeField(source="check_in", read_only=True)
    checkOutTime = serializers.DateTimeField(source="check_out", read_only=True)

    def get_checkIn(self, obj):
        return services.format_time_label(obj.check_in)

    def get_checkOut(self, obj):
        return services.format_time_label(obj.check_out)



class AttendanceRecordSerializer(serializers.Serializer):
    """
    Matches the frontend's `AttendanceRecord` type exactly — the shape the
    admin Dashboard's live attendance feed / check-in-out list consumes
    (hooks/useAttendanceRecords.ts).
    """

    id = serializers.CharField()
    employee = EmployeeMiniSerializer()
    checkIn = serializers.SerializerMethodField()
    checkOut = serializers.SerializerMethodField()
    sessions = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    def get_checkIn(self, obj):
        first = obj.sessions.order_by("check_in").first() if services.is_persisted(obj) else None
        return services.format_time_label(first.check_in) if first else None

    def get_checkOut(self, obj):
        last = obj.sessions.order_by("-check_in").first() if services.is_persisted(obj) else None
        return services.format_time_label(last.check_out) if last else None

    def get_sessions(self, obj):
        if not services.is_persisted(obj):
            return []
        return AttendanceSessionSerializer(obj.sessions.order_by("check_in"), many=True).data

    def get_status(self, obj):
        return services.compute_status(obj)


class DailyAttendanceRecordSerializer(serializers.Serializer):
    """
    Matches the frontend's `DailyAttendanceRecord` type — same shape as
    AttendanceRecord but keyed by `date` (+ `hoursWorked`) instead of a
    nested `employee`/`id`. Powers day/week/range list views for a single
    employee (e.g. My Attendance history table, timeline/list/calendar
    views).
    """

    date = serializers.SerializerMethodField()
    checkIn = serializers.SerializerMethodField()
    checkOut = serializers.SerializerMethodField()
    sessions = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    hoursWorked = serializers.SerializerMethodField()

    def get_date(self, obj):
        return services.format_date_label(obj.date)

    def get_checkIn(self, obj):
        first = obj.sessions.order_by("check_in").first() if services.is_persisted(obj) else None
        return services.format_time_label(first.check_in) if first else None

    def get_checkOut(self, obj):
        last = obj.sessions.order_by("-check_in").first() if services.is_persisted(obj) else None
        return services.format_time_label(last.check_out) if last else None

    def get_sessions(self, obj):
        if not services.is_persisted(obj):
            return []
        return AttendanceSessionSerializer(obj.sessions.order_by("check_in"), many=True).data

    def get_status(self, obj):
        return services.compute_status(obj)

    def get_hoursWorked(self, obj):
        from .models import DailyAttendanceFact

        if obj.day_type != DailyAttendanceFact.DayType.WORKED:
            return None
        return services.compute_hours_worked(obj, count_open=False)


class EmployeeAttendanceLogEntrySerializer(DailyAttendanceRecordSerializer):
    """
    Matches the frontend's `EmployeeAttendanceLogEntry` type — adds `id`
    and swaps the live `AttendanceStatus` for the historical
    `EmployeeAttendanceLogStatus` (no 'late'/'working' distinction, since
    this is a closed-out log row, not a live view).
    """

    id = serializers.CharField()
    payableHours = serializers.SerializerMethodField()
    overtimeHours = serializers.SerializerMethodField()

    def _payroll_record(self, obj):
        return next((row for row in obj.employee.daily_salary_records.all() if row.date == obj.date), None)

    def get_payableHours(self, obj):
        record = self._payroll_record(obj)
        return record.details.get("payable_hours") if record else None

    def get_overtimeHours(self, obj):
        record = self._payroll_record(obj)
        if not record:
            return None
        return (record.overtime_minutes // 30) / 2

    def get_status(self, obj):
        payroll = self._payroll_record(obj)
        if payroll and payroll.details.get("status"):
            return payroll.details["status"]
        return services.compute_log_status(obj)
