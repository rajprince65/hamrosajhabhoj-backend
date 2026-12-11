from datetime import datetime as dt
from datetime import time as time_cls

from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user
from resturents.mixins import TenantScopedQuerysetMixin
from table_management.models import Table

from . import services
from .models import CalendarEvent, EventSeries, EventStatus, EventType, ExternalEventDetail, TaskDetail
from .serializers import BulkTaskInputSerializer, CalendarEventSerializer, EventInputSerializer


def _calendar_error_response(exc: services.CalendarError) -> Response:
    body = {"detail": str(exc), "code": exc.code}
    if isinstance(exc, services.TableConflictError):
        body["conflictingEventId"] = str(exc.conflicting_event.id)
    return Response(body, status=exc.status_code)


class CalendarEventViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """/calendar/events/ — list/retrieve/create/update/delete.

    List always expects `start`/`end` query params (FullCalendar's own
    `datesSet` callback fires with exactly the visible range on every
    render/navigation, so the frontend already has these on hand) and
    optionally filters by `type`, `status` (defaults to excluding
    cancelled) and `tableId`.

    Update/delete take an optional `scope` query param — "only" (default),
    "following" or "all" — used only when the event belongs to a recurring
    series; see services.delete_event / _apply_update below.
    """

    queryset = CalendarEvent.objects.select_related(
        "reservation", "reservation__table", "task", "external", "series"
    )
    serializer_class = CalendarEventSerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("calendar.view")()]
        if self.action == "create":
            return [IsAuthenticated(), HasRestaurantPermission("calendar.create")()]
        if self.action in ("update", "partial_update"):
            return [IsAuthenticated(), HasRestaurantPermission("calendar.update")()]
        if self.action == "destroy":
            return [IsAuthenticated(), HasRestaurantPermission("calendar.delete")()]
        return [IsAuthenticated()]

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        start = params.get("start")
        end = params.get("end")
        if start:
            qs = qs.filter(end_date__gte=start)
        if end:
            qs = qs.filter(start_date__lte=end)
        if params.get("type"):
            qs = qs.filter(event_type=params["type"])
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        else:
            qs = qs.exclude(status=EventStatus.CANCELLED)
        if params.get("tableId"):
            qs = qs.filter(reservation__table_id=params["tableId"])
        return qs

    # ── create ──────────────────────────────────────────────────────────

    def create(self, request, *args, **kwargs):
        body = EventInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        try:
            event = self._save_new(data)
        except services.CalendarError as exc:
            return _calendar_error_response(exc)
        return Response(CalendarEventSerializer(event).data, status=status.HTTP_201_CREATED)

    def _save_new(self, data) -> CalendarEvent:
        recurrence = data.get("recurrence")
        restaurant = self._get_restaurant()
        if recurrence:
            series = EventSeries.objects.create(restaurant=restaurant, **recurrence)
            template = self._template_from_input(data)
            occurrences = services.generate_occurrences(
                series, template, data["start_date"], created_by=self.request.user
            )
            if not occurrences:
                raise services.CalendarError("Recurrence rule produced no occurrences.", code="empty_series")
            return occurrences[0]

        task_priority = data.get("task", {}).get("priority") if data["type"] == EventType.TASK else None
        event = CalendarEvent.objects.create(
            restaurant=restaurant,
            event_type=data["type"],
            category=services.derive_category(data["type"], task_priority),
            start_date=data["start_date"],
            end_date=data["end_date"],
            start_time=data.get("start_time"),
            end_time=data.get("end_time"),
            created_by=self.request.user,
        )
        try:
            self._save_detail(event, data)
        except services.CalendarError:
            event.delete()
            raise
        return event

    def _save_detail(self, event: CalendarEvent, data) -> None:
        if event.event_type == EventType.RESERVATION:
            reservation = dict(data["reservation"])
            table = reservation.pop("table", None)
            services.save_reservation(event, reservation, table=table)
        elif event.event_type == EventType.TASK:
            TaskDetail.objects.create(event=event, **data["task"])
        elif event.event_type == EventType.EXTERNAL:
            ExternalEventDetail.objects.create(event=event, **data["external"])

    def _template_from_input(self, data) -> services.OccurrenceTemplate:
        reservation = task = external = None
        table = None
        if data["type"] == EventType.RESERVATION:
            reservation = dict(data["reservation"])
            table = reservation.pop("table", None)
        elif data["type"] == EventType.TASK:
            task = data["task"]
        elif data["type"] == EventType.EXTERNAL:
            external = data["external"]
        return services.OccurrenceTemplate(
            event_type=data["type"], start_time=data.get("start_time"), end_time=data.get("end_time"),
            duration_days=(data["end_date"] - data["start_date"]).days,
            reservation=reservation, task=task, external=external, table=table,
        )

    # ── update ──────────────────────────────────────────────────────────

    def update(self, request, *args, **kwargs):
        event = self.get_object()
        body = EventInputSerializer(data=request.data, partial=kwargs.get("partial", False))
        body.is_valid(raise_exception=True)
        data = body.validated_data
        scope = request.query_params.get("scope", "only")
        try:
            updated = self._apply_update(event, data, scope)
        except services.CalendarError as exc:
            return _calendar_error_response(exc)
        return Response(CalendarEventSerializer(updated).data)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)

    def _apply_update(self, event: CalendarEvent, data, scope: str) -> CalendarEvent:
        targets = [event]
        if event.series_id and scope != "only":
            qs = event.series.occurrences.filter(is_series_exception=False)
            if scope == "following":
                qs = qs.filter(start_date__gte=event.start_date)
            targets = list(qs)
        elif event.series_id:
            event.is_series_exception = True

        for target in targets:
            for field in ("start_time", "end_time"):
                if field in data:
                    setattr(target, field, data[field])
            if "task" in data and hasattr(target, "task"):
                for k, v in data["task"].items():
                    setattr(target.task, k, v)
                target.task.save()
                target.category = services.derive_category(target.event_type, target.task.priority)
            if "reservation" in data and hasattr(target, "reservation"):
                reservation = dict(data["reservation"])
                table = reservation.pop("table", None)
                services.save_reservation(target, reservation, table=table)
            if "external" in data and hasattr(target, "external"):
                for k, v in data["external"].items():
                    setattr(target.external, k, v)
                target.external.save()
            target.save()
        return targets[0]

    # ── delete ──────────────────────────────────────────────────────────

    def destroy(self, request, *args, **kwargs):
        event = self.get_object()
        scope = request.query_params.get("scope", "only")
        try:
            services.delete_event(event, scope=scope)
        except services.CalendarError as exc:
            return _calendar_error_response(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class BulkTaskCreateView(APIView):
    """POST /calendar/events/bulk-tasks/ — EventForm.tsx's "Add N Tasks"
    button. Each task becomes its own CalendarEvent (so it can later be
    completed/moved/deleted independently), all sharing one date/time."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("calendar.create")]

    def post(self, request):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        body = BulkTaskInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        events = []
        for task_data in data["tasks"]:
            event = CalendarEvent.objects.create(
                restaurant=restaurant,
                event_type=EventType.TASK,
                category=services.derive_category(EventType.TASK, task_data.get("priority")),
                start_date=data["start_date"],
                end_date=data["end_date"],
                start_time=data.get("start_time"),
                end_time=data.get("end_time"),
                created_by=request.user,
            )
            TaskDetail.objects.create(event=event, **task_data)
            events.append(event)
        return Response(CalendarEventSerializer(events, many=True).data, status=status.HTTP_201_CREATED)


class TableAvailabilityView(APIView):
    """GET /calendar/tables/{table_id}/availability/?date=&startTime=&endTime=
    — lets the reservation form check a table before submitting, using the
    exact same rule the save path enforces (services.check_table_conflict),
    so the UI never shows "available" for something the POST would then
    reject."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("calendar.view")]

    def get(self, request, table_id):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        table = get_object_or_404(Table, pk=table_id, floor__restaurant=restaurant)
        event_date = request.query_params.get("date")
        start_time_str = request.query_params.get("startTime")
        end_time_str = request.query_params.get("endTime")
        if not (event_date and start_time_str):
            return Response({"detail": "date and startTime are required."}, status=400)

        start_time = time_cls.fromisoformat(start_time_str)
        end_time = time_cls.fromisoformat(end_time_str) if end_time_str else None

        try:
            services.check_table_conflict(
                table=table, start_date=event_date, end_date=event_date,
                start_time=start_time, end_time=end_time,
            )
        except services.TableConflictError as exc:
            return Response({"available": False, "detail": str(exc)})
        return Response({"available": True})