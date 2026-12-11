from django.urls import path
from rest_framework.routers import SimpleRouter

from .summary import DueSummaryView
from .views import CustomerDueViewSet, SupplierDueViewSet

router = SimpleRouter()
router.register(r"dues/customers", CustomerDueViewSet, basename="due-customer")
router.register(r"dues/suppliers", SupplierDueViewSet, basename="due-supplier")

urlpatterns = [
    # Dashboard stat cards — one call for both customer and supplier ledgers.
    path("dues/summary/", DueSummaryView.as_view(), name="due-summary"),
    *router.urls,
]