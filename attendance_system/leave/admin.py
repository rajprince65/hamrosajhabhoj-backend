# src/attendance_system/leave/admin.py
from django.contrib import admin

from .models import CalendarEntry, LeavePolicy, LeaveRequest, WorkingDaysConfig


@admin.register(LeavePolicy)
class LeavePolicyAdmin(admin.ModelAdmin):
    list_display = ("name", "annual_quota", "accrual_type", "requires_approval", "is_active")
    list_filter = ("accrual_type", "is_active", "gender_restriction")
    search_fields = ("name",)


@admin.register(LeaveRequest)
class LeaveRequestAdmin(admin.ModelAdmin):
    list_display = (
        "employee",
        "leave_type",
        "duration",
        "start_date",
        "end_date",
        "total_days",
        "status",
        "applied_on",
    )
    list_filter = ("leave_type", "status", "duration")
    search_fields = ("employee__name", "reason")
    autocomplete_fields = ["employee"]


@admin.register(CalendarEntry)
class CalendarEntryAdmin(admin.ModelAdmin):
    list_display = ("title", "date", "type", "recurring_yearly")
    list_filter = ("type", "recurring_yearly")
    search_fields = ("title",)


@admin.register(WorkingDaysConfig)
class WorkingDaysConfigAdmin(admin.ModelAdmin):
    list_display = ("working_weekdays",)

    def has_add_permission(self, request):
        # Singleton — created lazily via WorkingDaysConfig.get_solo();
        # allowing manual "add" from the admin risks a second stray row.
        return False