from datetime import time

from django.db.models import Q, Value
from django.db.models.functions import Concat
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from .models import WorkSchedule
from .serializers import EmployeeSerializer, WorkScheduleSerializer
from attendance_system.common.permissions import AttendanceManagePermission, AttendanceReadPermission
from attendance_system.common.tenancy import employees_for_request


class EmployeePagination(PageNumberPagination):
    """
    Matches the frontend's current client-side PAGE_SIZE (hooks/
    useEmployees.ts) so pagination doesn't visibly change once the mock
    data is swapped for this endpoint. Host projects can request a larger
    page via ?page_size=, up to max_page_size.
    """

    page_size = 6
    page_size_query_param = "page_size"
    max_page_size = 100


class EmployeeViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    list/retrieve/update/destroy, plus:

    - GET /employees/departments/       — distinct department list
    - work-schedule endpoints (see below).

    There is deliberately no create: an employee profile is the HR side of a
    user account and is created automatically with the user's restaurant
    membership. Add people from the Users page.
    """

    serializer_class = EmployeeSerializer
    pagination_class = EmployeePagination

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [AttendanceReadPermission()]
        return [AttendanceManagePermission()]

    def get_queryset(self):
        qs = employees_for_request(self.request).select_related("user", "tenant")
        search = self.request.query_params.get("search")
        department = self.request.query_params.get("department")
        if search:
            qs = qs.annotate(
                _full_name=Concat("user__first_name", Value(" "), "user__last_name")
            ).filter(
                Q(_full_name__icontains=search)
                | Q(user__email__icontains=search)
                | Q(role__icontains=search)
                | Q(department__icontains=search)
            )
        if department:
            qs = qs.filter(department=department)
        return qs

    @action(detail=False, methods=["get"], url_path="departments", url_name="departments")
    def departments(self, request):
        values = (
            employees_for_request(request).exclude(department="")
            .order_by("department")
            .values_list("department", flat=True)
            .distinct()
        )
        return Response(list(values))

    @action(
        detail=True,
        methods=["get", "post"],
        url_path="work-schedules",
        url_name="work-schedules",
    )
    def work_schedules(self, request, pk=None):
        """
        GET  /employees/{id}/work-schedules/   — list all shifts for this employee.
        POST /employees/{id}/work-schedules/   — add a new shift.

        Body for POST: { shiftName, isDefault, shiftStart, shiftEnd,
                         hoursPerDay, breakMinutes, workingDaysPerWeek, weeklyOffDays }
        """
        employee = self.get_object()
        if request.method == "GET":
            schedules = employee.work_schedules.all()
            return Response(WorkScheduleSerializer(schedules, many=True).data)

        serializer = WorkScheduleSerializer(
            data=request.data, context={"employee": employee}
        )
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()
        return Response(WorkScheduleSerializer(instance).data, status=201)

    @action(
        detail=True,
        methods=["get", "patch", "delete"],
        url_path=r"work-schedules/(?P<schedule_id>[^/.]+)",
        url_name="work-schedule-detail",
    )
    def work_schedule_detail(self, request, pk=None, schedule_id=None):
        """
        GET    /employees/{id}/work-schedules/{schedule_id}/   — get one shift.
        PATCH  /employees/{id}/work-schedules/{schedule_id}/   — update a shift.
        DELETE /employees/{id}/work-schedules/{schedule_id}/   — remove a shift.
        """
        employee = self.get_object()
        schedule = WorkSchedule.objects.filter(pk=schedule_id, employee=employee).first()
        if schedule is None:
            return Response({"detail": "Work schedule not found."}, status=404)

        if request.method == "GET":
            return Response(WorkScheduleSerializer(schedule).data)

        if request.method == "DELETE":
            schedule.delete()
            return Response(status=204)

        serializer = WorkScheduleSerializer(schedule, data=request.data, partial=True, context={"employee": employee})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(WorkScheduleSerializer(schedule).data)

    # ------------------------------------------------------------------ #
    # Backward-compat alias: GET /employees/{id}/work-schedule/ returns
    # the default schedule (or first if none is marked default), so
    # existing frontend calls still work unchanged.
    # ------------------------------------------------------------------ #
    @action(
        detail=True,
        methods=["get", "patch"],
        url_path="work-schedule",
        url_name="work-schedule",
    )
    def work_schedule(self, request, pk=None):
        employee = self.get_object()
        schedule = (
            employee.work_schedules.filter(is_default=True).first()
            or employee.work_schedules.first()
        )
        if schedule is None:
            # Auto-create a default schedule if none exists (preserves old behaviour).
            schedule = WorkSchedule.objects.create(
                employee=employee,
                shift_name="",
                is_default=True,
                shift_start=time(9, 0),
                shift_end=time(17, 0),
                hours_per_day=8,
            )
        if request.method == "GET":
            return Response(WorkScheduleSerializer(schedule).data)

        serializer = WorkScheduleSerializer(schedule, data=request.data, partial=True, context={"employee": employee})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(WorkScheduleSerializer(schedule).data)