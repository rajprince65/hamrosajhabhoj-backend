from django.urls import include, path
from rest_framework.routers import SimpleRouter

from .views import (
    BillPreviewView,
    BillSettleView,
    BillViewSet,
    CustomerListCreateView,
    DigitalPaymentOptionsView,
)

router = SimpleRouter()
router.register(r"bills", BillViewSet, basename="bill")

urlpatterns = [
    path("billing/orders/<uuid:order_id>/preview/", BillPreviewView.as_view(), name="bill-preview"),
    path("billing/orders/<uuid:order_id>/settle/", BillSettleView.as_view(), name="bill-settle"),
    path("billing/customers/", CustomerListCreateView.as_view(), name="bill-customers"),
    path(
        "billing/digital-payment-options/",
        DigitalPaymentOptionsView.as_view(),
        name="bill-digital-payment-options",
    ),
    path("billing/", include(router.urls)),
]