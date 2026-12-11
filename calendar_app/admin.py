from django.contrib import admin

from .models import CalendarEvent, EventSeries, ExternalEventDetail, ReservationDetail, TaskDetail


class ReservationInline(admin.StackedInline):
    model = ReservationDetail
    extra = 0


class TaskInline(admin.StackedInline):
    model = TaskDetail
    extra = 0


class ExternalInline(admin.StackedInline):
    model = ExternalEventDetail
    extra = 0


@admin.register(CalendarEvent)
class CalendarEventAdmin(admin.ModelAdmin):
    list_display = ["id", "restaurant", "event_type", "category", "status", "start_date", "start_time", "series"]
    list_filter = ["restaurant", "event_type", "category", "status"]
    search_fields = ["id"]
    inlines = [ReservationInline, TaskInline, ExternalInline]


@admin.register(EventSeries)
class EventSeriesAdmin(admin.ModelAdmin):
    list_display = ["id", "restaurant", "frequency", "interval", "ends_on", "occurrence_count"]
    list_filter = ["restaurant", "frequency"]