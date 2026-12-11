from django.urls import path

from .views import (
    HeartbeatView,
    SessionEndView,
    UsageRestaurantListView,
    UsageRestaurantUsersView,
    UsageSummaryView,
)

urlpatterns = [
    path("heartbeat/", HeartbeatView.as_view()),
    path("session/end/", SessionEndView.as_view()),
    path("summary/", UsageSummaryView.as_view()),
    path("restaurants/", UsageRestaurantListView.as_view()),
    path("restaurants/<int:restaurant_id>/users/", UsageRestaurantUsersView.as_view()),
]