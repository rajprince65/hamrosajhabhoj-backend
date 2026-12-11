# src/attendance_system/attendance/urls.py
from django.urls import path

from .views import (
    CheckInView,
    CheckOutView,
    EmployeeAttendanceLogView,
    EmployeeAttendanceRangeView,
    MyAttendanceView,
    TodayAttendanceListView,
)

app_name = "attendance"

urlpatterns = [
    path("attendance/check-in/", CheckInView.as_view(), name="check-in"),
    path("attendance/check-out/", CheckOutView.as_view(), name="check-out"),
    path("attendance/today/", TodayAttendanceListView.as_view(), name="today"),
    path("attendance/my/", MyAttendanceView.as_view(), name="my-attendance"),
    path(
        "attendance/employees/<uuid:employee_id>/range/",
        EmployeeAttendanceRangeView.as_view(),
        name="employee-range",
    ),
    path(
        "attendance/employees/<uuid:employee_id>/log/",
        EmployeeAttendanceLogView.as_view(),
        name="employee-log",
    ),
]