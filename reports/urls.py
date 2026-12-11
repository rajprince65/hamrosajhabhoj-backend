"""Mount in the project's urls.py:

    path("api/reports/", include("reports.api.urls")),
"""
from django.urls import path

from . import views

urlpatterns = [
    path("summary/", views.SummaryView.as_view(), name="reports-summary"),
    path("revenue-overview/", views.RevenueOverviewView.as_view(), name="reports-revenue-overview"),
    path("revenue-target/", views.RevenueTargetView.as_view(), name="reports-revenue-target"),
    path("order-types/", views.OrderTypeView.as_view(), name="reports-order-types"),
    path("payment-methods/", views.PaymentMethodsView.as_view(), name="reports-payment-methods"),
    path("top-items/", views.TopItemsView.as_view(), name="reports-top-items"),
    path("table-occupancy/", views.TableOccupancyView.as_view(), name="reports-table-occupancy"),
    path("staff-performance/", views.StaffPerformanceView.as_view(), name="reports-staff-performance"),
    path("feedback/", views.FeedbackView.as_view(), name="reports-feedback"),
]