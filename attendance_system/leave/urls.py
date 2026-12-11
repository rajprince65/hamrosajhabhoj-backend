# src/attendance_system/leave/urls.py
from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    CalendarEntryViewSet,
    LeavePolicyViewSet,
    LeaveRequestViewSet,
    PersonalLeaveIntervalViewSet,
    ToggleWorkingWeekdayView,
    WorkingDaysConfigView,
)

app_name = "leave"

router = DefaultRouter()
router.register("leave-policies", LeavePolicyViewSet, basename="leave-policy")
router.register("leave-requests", LeaveRequestViewSet, basename="leave-request")
router.register("calendar-entries", CalendarEntryViewSet, basename="calendar-entry")
router.register(
    "personal-leave-intervals", PersonalLeaveIntervalViewSet, basename="personal-leave-interval"
)

urlpatterns = [
    path("calendar/working-days/", WorkingDaysConfigView.as_view(), name="working-days"),
    path(
        "calendar/working-days/toggle/",
        ToggleWorkingWeekdayView.as_view(),
        name="working-days-toggle",
    ),
] + router.urls