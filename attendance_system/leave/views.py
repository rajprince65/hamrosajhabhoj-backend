# src/attendance_system/leave/views.py
from datetime import date

from rest_framework import status as http_status
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from attendance_system.employees.models import Employee
from attendance_system.common.permissions import AttendanceManagePermission, AttendanceReadPermission
from attendance_system.common.tenancy import employees_for_request, tenant_for_request

from . import services
from .models import (
    CalendarEntry,
    LeavePolicy,
    LeaveRequest,
    LeaveRequestStatus,
    PersonalLeaveInterval,
    WorkingDaysConfig,
)
from .serializers import (
    CalendarEntrySerializer,
    LeavePolicySerializer,
    LeaveRequestSerializer,
    PersonalLeaveIntervalSerializer,
    WorkingDaysConfigSerializer,
)


def _get_employee_or_none(employee_id, request):
    if not employee_id:
        return None
    return employees_for_request(request).filter(pk=employee_id).first()


def _resolve_requesting_employee(request):
    """
    Same pattern as attendance.views.MyAttendanceView: prefer the
    authenticated user's linked Employee, fall back to ?employee_id= until
    Phase 6 wires up real auth/permissions.
    """
    employee = None
    if request.user.is_authenticated:
        employee = employees_for_request(request).filter(user=request.user).first()
    if employee is None:
        employee = _get_employee_or_none(request.query_params.get("employee_id"), request)
    return employee


class LeavePolicyViewSet(viewsets.ModelViewSet):
    """
    Standard CRUD, plus the two extras useLeavePolicies.ts already expects:
    - POST /leave-policies/{id}/toggle-active/ — matches `togglePolicyActive`.
    - GET  /leave-policies/stats/             — matches the hook's `stats` memo.
    """

    queryset = LeavePolicy.objects.all()
    serializer_class = LeavePolicySerializer
    pagination_class = None

    def get_permissions(self):
        return [AttendanceReadPermission() if self.action in ("list", "retrieve", "stats") else AttendanceManagePermission()]

    def get_queryset(self):
        tenant = tenant_for_request(self.request)
        return LeavePolicy.objects.filter(tenant=tenant) if tenant else LeavePolicy.objects.none()

    def perform_create(self, serializer):
        serializer.save(tenant=tenant_for_request(self.request))

    @action(detail=True, methods=["post"], url_path="toggle-active")
    def toggle_active(self, request, pk=None):
        policy = self.get_object()
        policy.is_active = not policy.is_active
        policy.save(update_fields=["is_active", "updated_at"])
        return Response(self.get_serializer(policy).data)

    @action(detail=False, methods=["get"])
    def stats(self, request):
        policies = list(self.get_queryset())
        active = [p for p in policies if p.is_active]
        return Response(
            {
                "totalPolicies": len(policies),
                "active": len(active),
                "totalQuota": sum(p.annual_quota for p in active),
            }
        )


class LeaveRequestViewSet(viewsets.ModelViewSet):
    """
    Submit/list/approve/reject flow behind LeaveRequestForm.tsx,
    MyLeaveRequestsList.tsx and Dashboard/LeaveRequestsCard.tsx.

    `status` isn't directly editable through update/patch — it only
    changes via the dedicated `approve`/`reject` actions below, so a
    decision always goes through `services.decide_leave_request` and gets
    a `decidedOn` stamp rather than being silently overwritten.
    """

    queryset = LeaveRequest.objects.select_related("employee", "employee__user").all()
    serializer_class = LeaveRequestSerializer

    def get_permissions(self):
        return [AttendanceReadPermission() if self.action in ("list", "retrieve", "mine") else AttendanceManagePermission()]

    def get_queryset(self):
        tenant = tenant_for_request(self.request)
        qs = super().get_queryset().filter(employee__tenant=tenant) if tenant else super().get_queryset().none()
        employee_id = self.request.query_params.get("employee_id")
        status_filter = self.request.query_params.get("status")
        if employee_id:
            qs = qs.filter(employee_id=employee_id)
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs

    @action(detail=False, methods=["get"], url_path="mine")
    def mine(self, request):
        """GET /leave-requests/mine/ — matches MyLeaveRequestsList.tsx's `requests`."""
        employee = _resolve_requesting_employee(request)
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
        requests = self.get_queryset().filter(employee=employee)
        return Response(self.get_serializer(requests, many=True).data)

    def perform_create(self, serializer):
        employee = serializer.validated_data.get("employee") or _resolve_requesting_employee(
            self.request
        )
        if employee is None:
            raise ValidationError(
                {
                    "employeeId": (
                        "employeeId is required (or authenticate as a user with an "
                        "attendance employee profile)."
                    )
                }
            )
        tenant = tenant_for_request(self.request)
        if tenant is None or employee.tenant_id != tenant.pk:
            raise ValidationError({"employeeId": "Employee does not belong to the active tenant."})
        serializer.save(employee=employee)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        leave_request = self.get_object()
        if leave_request.status != LeaveRequestStatus.PENDING:
            return Response(
                {"detail": "Only a pending request can be approved."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        services.decide_leave_request(
            leave_request, approve=True, note=request.data.get("note", "")
        )
        return Response(self.get_serializer(leave_request).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        leave_request = self.get_object()
        if leave_request.status != LeaveRequestStatus.PENDING:
            return Response(
                {"detail": "Only a pending request can be rejected."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        services.decide_leave_request(
            leave_request, approve=False, note=request.data.get("note", "")
        )
        return Response(self.get_serializer(leave_request).data)


class CalendarEntryViewSet(viewsets.ModelViewSet):
    """
    Backs useCompanyCalendar.ts's `entries`/`entriesForYear`/`entriesForMonth`.

    GET /calendar-entries/?year=2026        -> entriesForYear equivalent
    GET /calendar-entries/?year=2026&month=0 -> entriesForMonth equivalent (0 = January)
    GET /calendar-entries/stats/?year=2026  -> the hook's `stats` memo
    """

    queryset = CalendarEntry.objects.all()
    serializer_class = CalendarEntrySerializer

    def get_permissions(self):
        return [AttendanceReadPermission() if self.action in ("list", "retrieve", "stats") else AttendanceManagePermission()]

    def perform_create(self, serializer):
        serializer.save(tenant=tenant_for_request(self.request))

    def get_queryset(self):
        tenant = tenant_for_request(self.request)
        qs = super().get_queryset().filter(tenant=tenant) if tenant else super().get_queryset().none()
        year = self.request.query_params.get("year")
        month = self.request.query_params.get("month")
        if year:
            qs = services.calendar_entries_for_year(
                int(year), int(month) if month is not None else None
            ).filter(tenant=tenant)
        return qs

    @action(detail=False, methods=["get"])
    def stats(self, request):
        year = int(request.query_params.get("year", date.today().year))
        working_days = WorkingDaysConfig.get_solo(tenant_for_request(request))
        return Response(services.calendar_stats_for_year(
            year, working_days.working_weekdays, tenant_for_request(request)
        ))


class WorkingDaysConfigView(APIView):
    """
    GET/PATCH /calendar/working-days/ — the singleton config
    useCompanyCalendar.ts's `workingDays` reads from.

    PATCH replaces the full `workingWeekdays` list. For a single-day
    toggle (matching the hook's `toggleWorkingWeekday`), see
    `ToggleWorkingWeekdayView` below.
    """

    def get_permissions(self):
        if self.request.method == "GET":
            return [AttendanceReadPermission()]
        return [AttendanceManagePermission()]

    def get(self, request):
        return Response(WorkingDaysConfigSerializer(WorkingDaysConfig.get_solo(tenant_for_request(request))).data)

    def patch(self, request):
        config = WorkingDaysConfig.get_solo(tenant_for_request(request))
        serializer = WorkingDaysConfigSerializer(config, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class ToggleWorkingWeekdayView(APIView):
    """
    POST /calendar/working-days/toggle/  {"day": 3}

    Matches useCompanyCalendar.ts's `toggleWorkingWeekday` exactly: adds
    the day if absent, removes it if present, keeps the list sorted.
    """

    permission_classes = [AttendanceManagePermission]

    def post(self, request):
        try:
            day = int(request.data.get("day"))
        except (TypeError, ValueError):
            return Response(
                {"detail": "day is required and must be an integer 0-6."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        if day < 0 or day > 6:
            return Response(
                {"detail": "day must be between 0 (Sunday) and 6 (Saturday)."},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        config = WorkingDaysConfig.get_solo(tenant_for_request(request))
        weekdays = set(config.working_weekdays)
        if day in weekdays:
            weekdays.discard(day)
        else:
            weekdays.add(day)
        config.working_weekdays = sorted(weekdays)
        config.save(update_fields=["working_weekdays", "updated_at"])
        return Response(WorkingDaysConfigSerializer(config).data)


class PersonalLeaveIntervalViewSet(viewsets.ModelViewSet):
    """
    CRUD viewset for personal leave intervals (Item 4).
    Supports filtering by employee_id, date, and status.
    """

    queryset = PersonalLeaveInterval.objects.all()
    serializer_class = PersonalLeaveIntervalSerializer

    def get_permissions(self):
        return [AttendanceReadPermission() if self.action in ("list", "retrieve") else AttendanceManagePermission()]

    def get_queryset(self):
        tenant = tenant_for_request(self.request)
        qs = super().get_queryset().filter(employee__tenant=tenant) if tenant else super().get_queryset().none()
        emp_id = self.request.query_params.get("employee_id")
        if emp_id:
            qs = qs.filter(employee_id=emp_id)
        target_date = self.request.query_params.get("date")
        if target_date:
            qs = qs.filter(date=target_date)
        status = self.request.query_params.get("status")
        if status:
            qs = qs.filter(status=status)
        return qs.order_by("-date", "-start_datetime")
