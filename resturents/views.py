from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from accounts.permissions import HasRestaurantPermission, IsPlatformSuperUser
from accounts.services.rbac import get_restaurant_for_user

from .models import BankQrCode, DeliveryCharge, Restaurant
from .printing import build_bill_text
from .serializers import BankQrCodeSerializer, DeliveryChargeSerializer, RestaurantSerializer


class RestaurantViewSet(viewsets.ModelViewSet):
    """Restaurant profile (name, contact info, printer width) plus the
    printer-width picker and bill-printing endpoints. Bank QR rows are
    managed separately, via BankQrCodeViewSet."""

    queryset = Restaurant.objects.prefetch_related("bank_qr_codes", "delivery_charges")
    serializer_class = RestaurantSerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve", "printer_width_options", "print_bill"):
            return [permissions.IsAuthenticated(), HasRestaurantPermission("restaurant.view")()]
        if self.action in ("update", "partial_update"):
            return [permissions.IsAuthenticated(), HasRestaurantPermission("restaurant.update")()]
        if self.action in ("create", "destroy"):
            return [permissions.IsAuthenticated(), IsPlatformSuperUser()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if not user.is_authenticated:
            return qs.none()
        if user.is_superuser or user.is_platform_superuser:
            return qs
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(user)
        if restaurant:
            return qs.filter(id=restaurant.id)
        return qs.none()

    @action(detail=False, methods=["get"], url_path="printer-width-options")
    def printer_width_options(self, request):
        """Choices for the admin's printer-width dropdown."""
        return Response(
            [{"value": v, "label": l} for v, l in Restaurant.PRINTER_WIDTH_CHOICES]
        )

    @action(detail=True, methods=["post"], url_path="print-bill")
    def print_bill(self, request, pk=None):
        """Render a bill wrapped to this restaurant's configured printer
        width. Expects: {"table": "...", "items": [{"name","qty","price"}]}"""
        restaurant = self.get_object()
        text = build_bill_text(restaurant, request.data)
        return Response({"printer_width": restaurant.printer_width, "bill_text": text})


class BankQrCodeViewSet(viewsets.ModelViewSet):
    """CRUD for one restaurant's bank/wallet QR rows, nested under
    /restaurants/<restaurant_pk>/bank-qr-codes/. Each row is its own
    multipart request so the QR image upload stays simple."""

    serializer_class = BankQrCodeSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [permissions.IsAuthenticated(), HasRestaurantPermission("settings.view")()]
        return [permissions.IsAuthenticated(), HasRestaurantPermission("settings.update")()]

    def _is_scoped_user(self):
        user = self.request.user
        return user.is_authenticated and not (user.is_superuser or user.is_platform_superuser)

    def _get_user_restaurant_id(self):
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)
        return restaurant.id if restaurant else None

    def get_queryset(self):
        qs = BankQrCode.objects.filter(restaurant_id=self.kwargs["restaurant_pk"])
        if self._is_scoped_user():
            user_rid = self._get_user_restaurant_id()
            qs = qs.filter(restaurant_id=user_rid)
        return qs

    def perform_create(self, serializer):
        restaurant_pk = int(self.kwargs["restaurant_pk"])
        if self._is_scoped_user() and restaurant_pk != self._get_user_restaurant_id():
            raise PermissionDenied("You can only manage your own restaurant's bank QR codes.")
        serializer.save(restaurant_id=restaurant_pk)


class DeliveryChargeViewSet(viewsets.ModelViewSet):
    """CRUD for one restaurant's delivery-charge tiers (short / mid / long
    distance, or whatever the restaurant wants), nested under
    /restaurants/<restaurant_pk>/delivery-charges/. A restaurant admin can
    only touch their own restaurant's tiers; superusers can touch any."""

    serializer_class = DeliveryChargeSerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [permissions.IsAuthenticated(), HasRestaurantPermission("settings.view")()]
        return [permissions.IsAuthenticated(), HasRestaurantPermission("settings.update")()]

    def _is_scoped_user(self):
        user = self.request.user
        return user.is_authenticated and not (user.is_superuser or user.is_platform_superuser)

    def _get_user_restaurant_id(self):
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)
        return restaurant.id if restaurant else None

    def get_queryset(self):
        qs = DeliveryCharge.objects.filter(restaurant_id=self.kwargs["restaurant_pk"])
        if self._is_scoped_user():
            user_rid = self._get_user_restaurant_id()
            qs = qs.filter(restaurant_id=user_rid)
        return qs

    def perform_create(self, serializer):
        restaurant_pk = int(self.kwargs["restaurant_pk"])
        if self._is_scoped_user() and restaurant_pk != self._get_user_restaurant_id():
            raise PermissionDenied("You can only manage your own restaurant's delivery charges.")
        serializer.save(restaurant_id=restaurant_pk)