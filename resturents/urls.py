from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import BankQrCodeViewSet, DeliveryChargeViewSet, RestaurantViewSet

router = DefaultRouter()
router.register(r"restaurants", RestaurantViewSet, basename="restaurant")

bank_qr_list = BankQrCodeViewSet.as_view({"get": "list", "post": "create"})
bank_qr_detail = BankQrCodeViewSet.as_view(
    {"get": "retrieve", "patch": "partial_update", "put": "update", "delete": "destroy"}
)

delivery_charge_list = DeliveryChargeViewSet.as_view({"get": "list", "post": "create"})
delivery_charge_detail = DeliveryChargeViewSet.as_view(
    {"get": "retrieve", "patch": "partial_update", "put": "update", "delete": "destroy"}
)

urlpatterns = router.urls + [
    path(
        "restaurants/<int:restaurant_pk>/bank-qr-codes/",
        bank_qr_list,
        name="restaurant-bank-qr-list",
    ),
    path(
        "restaurants/<int:restaurant_pk>/bank-qr-codes/<int:pk>/",
        bank_qr_detail,
        name="restaurant-bank-qr-detail",
    ),
    path(
        "restaurants/<int:restaurant_pk>/delivery-charges/",
        delivery_charge_list,
        name="restaurant-delivery-charge-list",
    ),
    path(
        "restaurants/<int:restaurant_pk>/delivery-charges/<int:pk>/",
        delivery_charge_detail,
        name="restaurant-delivery-charge-detail",
    ),
]