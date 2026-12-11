# src/attendance_system/attendance/admin.py
from django.contrib import admin

from .models import AttendanceSession, DailyAttendanceFact


class AttendanceSessionInline(admin.TabularInline):
    model = AttendanceSession
    extra = 0


@admin.register(DailyAttendanceFact)
class DailyAttendanceFactAdmin(admin.ModelAdmin):
    list_display = ("employee", "date", "day_type", "personal_leave_minutes")
    list_filter = ("day_type", "date")
    search_fields = ("employee__name",)
    inlines = [AttendanceSessionInline]