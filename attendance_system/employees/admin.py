from django.contrib import admin

from .models import Employee, WorkSchedule


class WorkScheduleInline(admin.StackedInline):
    model = WorkSchedule
    extra = 0


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "role", "department", "shift", "is_active", "joined_on")
    list_filter = ("department", "is_active")
    search_fields = ("user__first_name", "user__last_name", "user__email", "role", "department")
    raw_id_fields = ("user",)
    list_select_related = ("user",)
    inlines = [WorkScheduleInline]