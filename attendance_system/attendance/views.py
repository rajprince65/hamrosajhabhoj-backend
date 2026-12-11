# src/attendance_system/attendance/views.py
from datetime import datetime, timedelta

from django.utils import timezone
from rest_framework import status as http_status
from rest_framework.response import Response
from rest_framework.views import APIView

from attendance_system.employees.models import Employee
from attendance_system.common.permissions import AttendanceManagePermission, AttendanceReadPermission
from attendance_system.common.tenancy import employees_for_request

from . import services
from .models import DailyAttendanceFact
from .serializers import (
    AttendanceRecordSerializer,
    DailyAttendanceRecordSerializer,
    EmployeeAttendanceLogEntrySerializer,
)


def _get_employee_or_none(employee_id, request):
    if not employee_id:
        return None
    return employees_for_request(request).filter(pk=employee_id).first()


def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


class CheckInView(APIView):
    permission_classes = [AttendanceManagePermission]
    """
    POST /attendance/check-in/  {"employee_id": "<uuid>"}

    Admin/assigned-worker action — matches hooks/useAttendanceRecords.ts's
    `checkIn`. Per that hook's own comment, employees don't check
    themselves in/out; that will be enforced properly once Phase 6 wires
    up permission classes. Until then this trusts whatever employee_id
    it's given.
    """

    def post(self, request):
        employee = _get_employee_or_none(request.data.get("employee_id"), request)
        if employee is None:
            return Response(
                {"detail": "employee_id is required and must reference an existing employee."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        fact, _session, error = services.record_check_in(employee)
        if error:
            return Response({"detail": error}, status=http_status.HTTP_400_BAD_REQUEST)
        return Response(AttendanceRecordSerializer(fact).data)


class CheckOutView(APIView):
    permission_classes = [AttendanceManagePermission]
    """POST /attendance/check-out/  {"employee_id": "<uuid>"}"""

    def post(self, request):
        employee = _get_employee_or_none(request.data.get("employee_id"), request)
        if employee is None:
            return Response(
                {"detail": "employee_id is required and must reference an existing employee."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        fact, _session, error = services.record_check_out(employee)
        if error:
            return Response({"detail": error}, status=http_status.HTTP_400_BAD_REQUEST)
        return Response(AttendanceRecordSerializer(fact).data)


class TodayAttendanceListView(APIView):
    permission_classes = [AttendanceReadPermission]
    """
    GET /attendance/today/

    One row per active employee for the current date — matches
    hooks/useAttendanceRecords.ts's `records`. Employees with no
    DailyAttendanceFact yet today are synthesized as unsaved 'absent' rows
    rather than left out, so the dashboard's headcount always matches the
    employee roster.
    """

    def get(self, request):
        today = timezone.localdate()
        employees = employees_for_request(request).filter(is_active=True)
        facts_by_employee = {
            f.employee_id: f
            for f in DailyAttendanceFact.objects.filter(
                date=today, employee__in=employees
            ).select_related("employee__user").prefetch_related("sessions")
        }
        rows = []
        for employee in employees:
            fact = facts_by_employee.get(employee.id)
            if fact is None:
                fact = DailyAttendanceFact(
                    employee=employee, date=today, day_type=DailyAttendanceFact.DayType.ABSENT
                )
            rows.append(fact)
        return Response(AttendanceRecordSerializer(rows, many=True).data)


class EmployeeAttendanceRangeView(APIView):
    permission_classes = [AttendanceReadPermission]
    """
    GET /attendance/employees/<employee_id>/range/?start=YYYY-MM-DD&end=YYYY-MM-DD

    Day-by-day `DailyAttendanceRecord` list for one employee across a date
    range — powers the timeline/list/calendar views
    (components/shared/Attendance*View.tsx) once wired to `days` from
    hooks/useAttendanceWeek.ts. Missing days are synthesized as unsaved
    'absent' rows so the range is always contiguous.
    """

    def get(self, request, employee_id):
        employee = _get_employee_or_none(employee_id, request)
        if employee is None:
            return Response({"detail": "Employee not found."}, status=http_status.HTTP_404_NOT_FOUND)

        start = _parse_date(request.query_params.get("start")) or timezone.localdate()
        end = _parse_date(request.query_params.get("end")) or start
        if end < start:
            start, end = end, start

        facts_by_date = {
            f.date: f
            for f in DailyAttendanceFact.objects.filter(
                employee=employee, date__range=[start, end]
            ).prefetch_related("sessions")
        }
        rows = []
        day = start
        while day <= end:
            fact = facts_by_date.get(day)
            if fact is None:
                fact = DailyAttendanceFact(
                    employee=employee, date=day, day_type=DailyAttendanceFact.DayType.ABSENT
                )
            rows.append(fact)
            day += timedelta(days=1)
        return Response(DailyAttendanceRecordSerializer(rows, many=True).data)


class EmployeeAttendanceLogView(APIView):
    permission_classes = [AttendanceReadPermission]
    """
    GET /attendance/employees/<employee_id>/log/?limit=20

    Most recent attendance days for one employee, in the
    `EmployeeAttendanceLogEntry` shape — powers the Attendance log tab
    (components/Employees/tabs/AttendanceLogTab.tsx). Unlike the range
    view above, this only returns days that actually have a record (no
    synthesized 'absent' padding), since it's a log of what happened, not
    a fixed calendar grid.
    """

    def get(self, request, employee_id):
        employee = _get_employee_or_none(employee_id, request)
        if employee is None:
            return Response({"detail": "Employee not found."}, status=http_status.HTTP_404_NOT_FOUND)

        try:
            limit = int(request.query_params.get("limit", 20))
        except ValueError:
            limit = 20

        facts = (
            DailyAttendanceFact.objects.filter(employee=employee)
            .order_by("-date")
            .prefetch_related("sessions", "employee__daily_salary_records")[:limit]
        )
        return Response(EmployeeAttendanceLogEntrySerializer(facts, many=True).data)


class MyAttendanceView(APIView):
    permission_classes = [AttendanceReadPermission]
    """
    GET /attendance/my/  (optionally ?employee_id=<uuid>)

    Scoped to the authenticated user's own Employee record — matches
    hooks/useMyAttendance.ts's `todayRecord`. Leave requests stay out of
    this endpoint (Phase 3 owns LeaveRequest); this only covers today's
    punches plus this month's summary.

    NOTE: until Phase 6 wires up real auth/permissions, this falls back to
    an `employee_id` query param when the request isn't authenticated, so
    it can be exercised without a login flow yet.
    """

    def get(self, request):
        employee = None
        if request.user.is_authenticated:
            employee = employees_for_request(request).filter(user=request.user).first()
        if employee is None:
            employee = _get_employee_or_none(request.query_params.get("employee_id"), request)
        if employee is None:
            return Response(
                {
                    "detail": (
                        "No employee record for this user. Pass ?employee_id= "
                        "until real auth is wired up in Phase 6."
                    )
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        today_fact = services.get_or_create_today_fact(employee)
        today = timezone.localdate()
        return Response(
            {
                "todayRecord": AttendanceRecordSerializer(today_fact).data,
                "summary": services.compute_month_summary(employee, today.year, today.month),
            }
        )
