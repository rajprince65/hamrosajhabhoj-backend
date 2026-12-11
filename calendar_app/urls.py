from django.urls import include, path
from rest_framework.routers import SimpleRouter

from .views import BulkTaskCreateView, CalendarEventViewSet, TableAvailabilityView

router = SimpleRouter()
router.register(r"events", CalendarEventViewSet, basename="calendar-event")

urlpatterns = [
    # Listed before the router include so it matches before the router's
    # own "calendar/events/<pk>/" pattern gets a chance to (SimpleRouter's
    # pk pattern is permissive enough to otherwise swallow this).
    path("calendar/events/bulk-tasks/", BulkTaskCreateView.as_view(), name="calendar-bulk-tasks"),
    path(
        "calendar/tables/<int:table_id>/availability/",
        TableAvailabilityView.as_view(),
        name="calendar-table-availability",
    ),
    path("calendar/", include(router.urls)),
]