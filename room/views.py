"""
Room app views — Phase 1.

Endpoints:
  GET/PATCH  /api/rooms/settings/
  GET/POST   /api/rooms/types/
  GET/PUT/PATCH/DELETE  /api/rooms/types/<id>/
  GET/POST   /api/rooms/rooms/
  GET/PUT/PATCH  /api/rooms/rooms/<id>/
  PATCH      /api/rooms/rooms/<id>/status/
  GET        /api/rooms/rooms/<id>/status-log/
  GET/POST   /api/rooms/guests/
  GET/PUT/PATCH  /api/rooms/guests/<id>/
"""
from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user

from .models import Guest, Room, RoomSettings, RoomStatus, RoomStatusLog, RoomType
from .serializers import (
    GuestSerializer,
    RoomSerializer,
    RoomSettingsSerializer,
    RoomStatusLogSerializer,
    RoomStatusUpdateSerializer,
    RoomTypeSerializer,
)
from .services import RoomStatusError, update_room_status


def _restaurant(request):
    return getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)


# ── Helpers for consistent error responses ────────────────────────────────────

def _not_found(msg="Not found."):
    return Response({"detail": msg}, status=status.HTTP_404_NOT_FOUND)


def _bad(msg, code="invalid"):
    return Response({"detail": msg, "code": code}, status=status.HTTP_400_BAD_REQUEST)


def _conflict(msg, code="conflict"):
    return Response({"detail": msg, "code": code}, status=status.HTTP_409_CONFLICT)


# ── RoomSettings ─────────────────────────────────────────────────────────────

class RoomSettingsView(APIView):
    """GET / PATCH  /api/rooms/settings/

    GET  — returns the settings (auto-creating defaults if first access).
    PATCH — restaurant admins may update room settings.
    """

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("settings.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("settings.update")()]

    def _get_or_create_settings(self, restaurant):
        obj, _ = RoomSettings.objects.get_or_create(
            restaurant=restaurant,
        )
        return obj

    def get(self, request):
        restaurant = _restaurant(request)
        obj = self._get_or_create_settings(restaurant)
        return Response(RoomSettingsSerializer(obj).data)

    def patch(self, request):
        restaurant = _restaurant(request)
        obj = self._get_or_create_settings(restaurant)

        serializer = RoomSettingsSerializer(obj, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(RoomSettingsSerializer(obj).data)


# ── RoomType ─────────────────────────────────────────────────────────────────

class RoomTypeListCreateView(APIView):
    """GET  /api/rooms/types/   — list all active room types
       POST /api/rooms/types/   — create a new room type
    """

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("rooms.create")()]

    def get(self, request):
        restaurant = _restaurant(request)
        include_inactive = request.query_params.get("include_inactive", "false").lower() == "true"
        qs = RoomType.objects.filter(restaurant=restaurant)
        if not include_inactive:
            qs = qs.filter(is_active=True)
        return Response(RoomTypeSerializer(qs, many=True).data)

    def post(self, request):
        restaurant = _restaurant(request)
        serializer = RoomTypeSerializer(data=request.data, context={"restaurant": restaurant})
        serializer.is_valid(raise_exception=True)
        try:
            room_type = serializer.save(restaurant=restaurant)
        except IntegrityError:
            return _conflict("A room type with that name already exists.", "duplicate_name")
        return Response(RoomTypeSerializer(room_type).data, status=status.HTTP_201_CREATED)


class RoomTypeDetailView(APIView):
    """GET / PUT / PATCH / DELETE  /api/rooms/types/<id>/"""

    def _get_object(self, request, pk):
        restaurant = _restaurant(request)
        return get_object_or_404(RoomType, pk=pk, restaurant=restaurant)

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.view")()]
        if self.request.method == "DELETE":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.delete")()]
        return [IsAuthenticated(), HasRestaurantPermission("rooms.update")()]

    def get(self, request, pk):
        return Response(RoomTypeSerializer(self._get_object(request, pk)).data)

    def put(self, request, pk):
        obj = self._get_object(request, pk)
        s = RoomTypeSerializer(obj, data=request.data, context={"restaurant": _restaurant(request)})
        s.is_valid(raise_exception=True)
        s.save()
        return Response(RoomTypeSerializer(obj).data)

    def patch(self, request, pk):
        obj = self._get_object(request, pk)
        s = RoomTypeSerializer(
            obj, data=request.data, partial=True,
            context={"restaurant": _restaurant(request)},
        )
        s.is_valid(raise_exception=True)
        s.save()
        return Response(RoomTypeSerializer(obj).data)

    def delete(self, request, pk):
        obj = self._get_object(request, pk)
        # Soft-delete: mark inactive rather than hard-delete so historical stays retain the name.
        if obj.rooms.filter(is_active=True).exists():
            return _conflict(
                "Cannot delete a room type that has active rooms. "
                "Move or deactivate the rooms first.",
                "has_active_rooms",
            )
        obj.is_active = False
        obj.save(update_fields=["is_active", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


# ── Room ─────────────────────────────────────────────────────────────────────

class RoomListCreateView(APIView):
    """GET  /api/rooms/rooms/   — list rooms (filterable by status)
       POST /api/rooms/rooms/   — create a room
    """

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("rooms.create")()]

    def get(self, request):
        restaurant = _restaurant(request)
        status_filter = request.query_params.get("status")
        include_inactive = request.query_params.get("include_inactive", "false").lower() == "true"
        qs = Room.objects.filter(restaurant=restaurant).select_related("room_type")
        if not include_inactive:
            qs = qs.filter(is_active=True)
        if status_filter:
            qs = qs.filter(status=status_filter)
        floor_filter = request.query_params.get("floor_or_wing")
        if floor_filter:
            qs = qs.filter(floor_or_wing__iexact=floor_filter)
        return Response(RoomSerializer(qs, many=True).data)

    def post(self, request):
        restaurant = _restaurant(request)
        serializer = RoomSerializer(data=request.data, context={"restaurant": restaurant})
        serializer.is_valid(raise_exception=True)
        try:
            room = serializer.save(restaurant=restaurant)
        except IntegrityError:
            return _conflict("A room with that number already exists.", "duplicate_room_number")
        return Response(RoomSerializer(room).data, status=status.HTTP_201_CREATED)


class RoomDetailView(APIView):
    """GET / PUT / PATCH  /api/rooms/rooms/<id>/"""

    def _get_object(self, request, pk):
        restaurant = _restaurant(request)
        return get_object_or_404(Room, pk=pk, restaurant=restaurant)

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("rooms.update")()]

    def get(self, request, pk):
        return Response(RoomSerializer(self._get_object(request, pk)).data)

    def put(self, request, pk):
        obj = self._get_object(request, pk)
        s = RoomSerializer(obj, data=request.data, context={"restaurant": _restaurant(request)})
        s.is_valid(raise_exception=True)
        s.save()
        return Response(RoomSerializer(obj).data)

    def patch(self, request, pk):
        obj = self._get_object(request, pk)
        s = RoomSerializer(
            obj, data=request.data, partial=True,
            context={"restaurant": _restaurant(request)},
        )
        s.is_valid(raise_exception=True)
        s.save()
        return Response(RoomSerializer(obj).data)


class RoomStatusUpdateView(APIView):
    """PATCH /api/rooms/rooms/<id>/status/

    Housekeeping endpoint: set available / dirty / maintenance.
    'occupied' is rejected here — it is set by check-in only.
    """

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("rooms.update")
    ]

    def patch(self, request, pk):
        restaurant = _restaurant(request)
        room = get_object_or_404(Room, pk=pk, restaurant=restaurant)
        s = RoomStatusUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            room = update_room_status(
                room,
                s.validated_data["status"],
                reason=s.validated_data.get("reason", ""),
                changed_by=request.user,
            )
        except RoomStatusError as exc:
            return _bad(str(exc), "invalid_transition")
        return Response(RoomSerializer(room).data)


class RoomStatusLogView(APIView):
    """GET /api/rooms/rooms/<id>/status-log/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("rooms.view")
    ]

    def get(self, request, pk):
        restaurant = _restaurant(request)
        room = get_object_or_404(Room, pk=pk, restaurant=restaurant)
        logs = RoomStatusLog.objects.filter(room=room).select_related("changed_by")[:100]
        return Response(RoomStatusLogSerializer(logs, many=True).data)


# ── Guest ─────────────────────────────────────────────────────────────────────

class GuestListCreateView(APIView):
    """GET  /api/rooms/guests/?search=   — search guest register
       POST /api/rooms/guests/           — create guest
    """

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("stays.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("stays.create")()]

    def get(self, request):
        restaurant = _restaurant(request)
        qs = Guest.objects.filter(restaurant=restaurant)
        search = request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(
                Q(full_name__icontains=search)
                | Q(phone__icontains=search)
                | Q(id_number__icontains=search)
            )
        return Response(GuestSerializer(qs[:50], many=True).data)

    def post(self, request):
        restaurant = _restaurant(request)
        serializer = GuestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        guest = serializer.save(restaurant=restaurant)
        return Response(GuestSerializer(guest).data, status=status.HTTP_201_CREATED)


class GuestDetailView(APIView):
    """GET / PUT / PATCH  /api/rooms/guests/<id>/"""

    def _get_object(self, request, pk):
        restaurant = _restaurant(request)
        return get_object_or_404(Guest, pk=pk, restaurant=restaurant)

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("stays.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("stays.update")()]

    def get(self, request, pk):
        return Response(GuestSerializer(self._get_object(request, pk)).data)

    def put(self, request, pk):
        obj = self._get_object(request, pk)
        s = GuestSerializer(obj, data=request.data)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(GuestSerializer(obj).data)

    def patch(self, request, pk):
        obj = self._get_object(request, pk)
        s = GuestSerializer(obj, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(GuestSerializer(obj).data)


# ─── Phase 2 Views: ExtraService & Stay Lifecycle ────────────────────────────

from decimal import Decimal, InvalidOperation

from .models import ExtraService, Stay, StayCharge
from .selectors import stays_for_restaurant
from .serializers import (
    AddAdditionalGuestSerializer,
    AddChargeSerializer,
    CheckInSerializer,
    ExtendStaySerializer,
    ExtraServiceSerializer,
    FolioPreviewSerializer,
    RecordPaymentSerializer,
    ShiftRoomSerializer,
    StayChargeSerializer,
    StayPaymentSerializer,
    StaySegmentSerializer,
    StaySerializer,
    VoidChargeSerializer,
)
from .services import (
    RoomServiceError,
    add_charge,
    add_guest_to_stay,
    check_in,
    extend_stay,
    preview_folio,
    record_payment,
    remove_guest_from_stay,
    shift_room,
    void_charge,
)


def _service_error(exc: RoomServiceError) -> Response:
    return Response({"detail": str(exc), "code": exc.code}, status=exc.status_code)


# ── ExtraService ─────────────────────────────────────────────────────────────

class ExtraServiceListCreateView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("rooms.create")()]

    def get(self, request):
        restaurant = _restaurant(request)
        include_inactive = request.query_params.get("include_inactive", "false").lower() == "true"
        qs = ExtraService.objects.filter(restaurant=restaurant)
        if not include_inactive:
            qs = qs.filter(is_active=True)
        return Response(ExtraServiceSerializer(qs, many=True).data)

    def post(self, request):
        restaurant = _restaurant(request)
        s = ExtraServiceSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            obj = s.save(restaurant=restaurant)
        except IntegrityError:
            return _conflict("An extra service with that name already exists.", "duplicate_name")
        return Response(ExtraServiceSerializer(obj).data, status=status.HTTP_201_CREATED)


class ExtraServiceDetailView(APIView):
    def _get_object(self, request, pk):
        return get_object_or_404(ExtraService, pk=pk, restaurant=_restaurant(request))

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.view")()]
        if self.request.method == "DELETE":
            return [IsAuthenticated(), HasRestaurantPermission("rooms.delete")()]
        return [IsAuthenticated(), HasRestaurantPermission("rooms.update")()]

    def get(self, request, pk):
        return Response(ExtraServiceSerializer(self._get_object(request, pk)).data)

    def put(self, request, pk):
        obj = self._get_object(request, pk)
        s = ExtraServiceSerializer(obj, data=request.data)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(ExtraServiceSerializer(obj).data)

    def patch(self, request, pk):
        obj = self._get_object(request, pk)
        s = ExtraServiceSerializer(obj, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(ExtraServiceSerializer(obj).data)

    def delete(self, request, pk):
        obj = self._get_object(request, pk)
        obj.is_active = False
        obj.save(update_fields=["is_active", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


# ── Stays ────────────────────────────────────────────────────────────────────

class StayListCreateView(APIView):
    """GET /api/rooms/stays/  (filterable by ?status=active|checked_out|cancelled)
       POST /api/rooms/stays/ (check-in)
    """

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("stays.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("stays.create")()]

    def get(self, request):
        restaurant = _restaurant(request)
        status_filter = request.query_params.get("status")
        qs = stays_for_restaurant(restaurant, status=status_filter)
        return Response(StaySerializer(qs[:100], many=True).data)

    def post(self, request):
        restaurant = _restaurant(request)
        s = CheckInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            stay = check_in(
                restaurant=restaurant,
                room_id=d["room_id"],
                additional_room_ids=d.get("additional_room_ids") or [],
                guest_id=d.get("guest_id"),
                guest_data=d.get("guest"),
                additional_guest_ids=d.get("additional_guest_ids"),
                additional_guests_data=d.get("additional_guests"),
                rate_mode=d.get("rate_mode"),
                expected_check_out_at=d.get("expected_check_out_at"),
                notes=d.get("notes", ""),
                advance_amount=d.get("advance_amount", Decimal("0")),
                advance_method=d.get("advance_method", "cash"),
                advance_provider=d.get("advance_provider", ""),
                taken_by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        stay = stays_for_restaurant(restaurant).get(pk=stay.pk)
        return Response(StaySerializer(stay).data, status=status.HTTP_201_CREATED)


class StayDetailView(APIView):
    """GET /api/rooms/stays/<id>/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.view")
    ]

    def get(self, request, pk):
        stay = get_object_or_404(stays_for_restaurant(_restaurant(request)), pk=pk)
        return Response(StaySerializer(stay).data)


class StayAdditionalGuestView(APIView):
    """POST /api/rooms/stays/<id>/guests/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def post(self, request, pk):
        restaurant = _restaurant(request)
        stay = get_object_or_404(Stay, pk=pk, restaurant=restaurant)
        s = AddAdditionalGuestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            add_guest_to_stay(
                stay=stay,
                restaurant=restaurant,
                guest_id=d.get("guest_id"),
                guest_data=d.get("guest"),
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        stay = stays_for_restaurant(restaurant).get(pk=stay.pk)
        return Response(StaySerializer(stay).data)


class StayAdditionalGuestDetailView(APIView):
    """DELETE /api/rooms/stays/<id>/guests/<gid>/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def delete(self, request, pk, gid):
        restaurant = _restaurant(request)
        stay = get_object_or_404(Stay, pk=pk, restaurant=restaurant)
        try:
            remove_guest_from_stay(stay=stay, guest_id=gid)
        except RoomServiceError as exc:
            return _service_error(exc)
        stay = stays_for_restaurant(restaurant).get(pk=stay.pk)
        return Response(StaySerializer(stay).data)


class StayFolioView(APIView):
    """GET /api/rooms/stays/<id>/folio/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.view")
    ]

    def get(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        qp = request.query_params

        def _dec(key):
            raw = qp.get(key)
            if raw is None or raw == "":
                return None
            try:
                return Decimal(raw)
            except InvalidOperation:
                return None

        try:
            folio = preview_folio(
                stay,
                discount_type=qp.get("discount_type") or "amount",
                discount_value=_dec("discount_value") or Decimal("0"),
                service_charge_type=qp.get("service_charge_type") or None,
                service_charge_value=_dec("service_charge_value"),
                vat_type=qp.get("vat_type") or None,
                vat_value=_dec("vat_value"),
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        return Response(FolioPreviewSerializer(folio).data)


class StayShiftRoomView(APIView):
    """POST /api/rooms/stays/<id>/shift-room/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def post(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        s = ShiftRoomSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            seg = shift_room(
                stay=stay,
                new_room_id=d["new_room_id"],
                from_room_id=d.get("from_room_id"),
                rate_mode=d.get("rate_mode"),
                reason=d.get("reason", ""),
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        return Response(StaySegmentSerializer(seg).data, status=status.HTTP_201_CREATED)


class StayExtendView(APIView):
    """POST /api/rooms/stays/<id>/extend/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def post(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        s = ExtendStaySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            stay = extend_stay(
                stay=stay,
                expected_check_out_at=s.validated_data["expected_check_out_at"],
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        stay = stays_for_restaurant(_restaurant(request)).get(pk=stay.pk)
        return Response(StaySerializer(stay).data)


class StayChargeCreateView(APIView):
    """POST /api/rooms/stays/<id>/charges/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def post(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        s = AddChargeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            charge = add_charge(
                stay=stay,
                kind=d["kind"],
                description=d.get("description", ""),
                quantity=d.get("quantity", Decimal("1")),
                unit_price=d.get("unit_price"),
                extra_service_id=d.get("extra_service_id"),
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        return Response(StayChargeSerializer(charge).data, status=status.HTTP_201_CREATED)


class StayChargeVoidView(APIView):
    """DELETE /api/rooms/stays/<id>/charges/<cid>/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def delete(self, request, pk, cid):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        charge = get_object_or_404(StayCharge, pk=cid, stay=stay)
        s = VoidChargeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            charge = void_charge(
                charge=charge,
                reason=s.validated_data["reason"],
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        return Response(StayChargeSerializer(charge).data)


class StayPaymentCreateView(APIView):
    """POST /api/rooms/stays/<id>/payments/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def post(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        s = RecordPaymentSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            payment = record_payment(
                stay=stay,
                amount=d["amount"],
                method=d["method"],
                digital_provider=d.get("digital_provider", ""),
                reference=d.get("reference", ""),
                note=d.get("note", ""),
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        return Response(StayPaymentSerializer(payment).data, status=status.HTTP_201_CREATED)


# ─── Phase 3 Views: Room Food Orders, Checkout & Invoices ────────────────────

from billing import services as billing_services
from orders.models import Order
from orders.serializers import OrderSerializer

from .models import StayInvoice, StayOrder
from .printing import build_invoice_text
from .serializers import (
    AddRoomToStaySerializer,
    CheckOutSerializer,
    RemoveRoomFromStaySerializer,
    RoomOrderCreateSerializer,
    StayInvoiceSerializer,
    StayOrderSerializer,
)
from .services import (
    add_items_to_room_order,
    add_room_to_stay,
    check_out,
    create_room_order,
    post_order_to_room,
    remove_room_from_stay,
)


class StayAddRoomView(APIView):
    """POST /api/rooms/stays/<id>/add-room/ — add an extra room to an active stay."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("stays.update")]

    def post(self, request, pk):
        restaurant = _restaurant(request)
        stay = get_object_or_404(Stay, pk=pk, restaurant=restaurant)
        s = AddRoomToStaySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            add_room_to_stay(
                stay=stay,
                room_id=d["room_id"],
                rate_mode=d.get("rate_mode"),
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        stay = stays_for_restaurant(restaurant).get(pk=stay.pk)
        return Response(StaySerializer(stay).data, status=status.HTTP_200_OK)


class StayRemoveRoomView(APIView):
    """POST /api/rooms/stays/<id>/remove-room/ — release one room from a multi-room stay."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("stays.update")]

    def post(self, request, pk):
        restaurant = _restaurant(request)
        stay = get_object_or_404(Stay, pk=pk, restaurant=restaurant)
        s = RemoveRoomFromStaySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            remove_room_from_stay(
                stay=stay,
                room_id=s.validated_data["room_id"],
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        stay = stays_for_restaurant(restaurant).get(pk=stay.pk)
        return Response(StaySerializer(stay).data, status=status.HTTP_200_OK)


class StayOrderListCreateView(APIView):
    """GET  /api/rooms/stays/<id>/orders/  — list orders linked to stay
       POST /api/rooms/stays/<id>/orders/  — place a room-service food order
    """

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("stays.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("orders.create")()]

    def get(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        links = list(StayOrder.objects.filter(stay=stay))
        order_ids = [link.order_id for link in links]
        linked_orders = Order.objects.filter(pk__in=order_ids).prefetch_related(
            "items__addons", "items__batches"
        )
        orders_by_id = {str(order.pk): order for order in linked_orders}
        return Response(StayOrderSerializer(
            links, many=True, context={"orders_by_id": orders_by_id}
        ).data)

    def post(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        s = RoomOrderCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            order = create_room_order(
                stay=stay,
                room_number=d.get("room_number") or None,
                items_payload=[
                    {
                        "menu_item_id": i["menuItemId"],
                        "variant_id": i.get("variantId"),
                        "addon_ids": i.get("addonIds", []),
                        "quantity": i["quantity"],
                        "note": i.get("note", ""),
                    }
                    for i in d["items"]
                ],
                comment=d.get("comment", ""),
                taken_by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        except billing_services.InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)


class RoomOrderItemsAddView(APIView):
    """POST /api/rooms/orders/<order id>/items/ — add menu items to a room order."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("orders.update")]

    def post(self, request, oid):
        serializer = RoomOrderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            order = add_items_to_room_order(
                order_id=oid,
                restaurant=_restaurant(request),
                items_payload=[
                    {
                        "menu_item_id": item["menuItemId"],
                        "variant_id": item.get("variantId"),
                        "addon_ids": item.get("addonIds", []),
                        "quantity": item["quantity"],
                        "note": item.get("note", ""),
                    }
                    for item in data["items"]
                ],
                taken_by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        except billing_services.InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response(OrderSerializer(order).data)


class RoomOrderPostView(APIView):
    """POST /api/rooms/orders/<order id>/post/ — charge the open room folio."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("stays.update")]

    def post(self, request, oid):
        restaurant = _restaurant(request)
        link = get_object_or_404(
            StayOrder.objects.select_related("stay"),
            order_id=oid,
            stay__restaurant=restaurant,
        )
        try:
            post_order_to_room(stay=link.stay, order_id=oid, by=request.user)
        except RoomServiceError as exc:
            return _service_error(exc)
        except billing_services.InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        order = get_object_or_404(Order, pk=oid, restaurant=restaurant)
        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)


class StayOrderPostView(APIView):
    """POST /api/rooms/stays/<id>/orders/<oid>/post/ — post served order to folio"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.update")
    ]

    def post(self, request, pk, oid):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        try:
            post_order_to_room(stay=stay, order_id=oid, by=request.user)
        except RoomServiceError as exc:
            return _service_error(exc)
        except billing_services.InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        order = get_object_or_404(Order, pk=oid, restaurant=stay.restaurant)
        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)


class StayCheckOutView(APIView):
    """POST /api/rooms/stays/<id>/checkout/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.checkout")
    ]

    def post(self, request, pk):
        stay = get_object_or_404(Stay, pk=pk, restaurant=_restaurant(request))
        s = CheckOutSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            invoice = check_out(
                stay=stay,
                discount_type=d.get("discount_type", "amount"),
                discount_value=d.get("discount_value", Decimal("0")),
                service_charge_type=d.get("service_charge_type"),
                service_charge_value=d.get("service_charge_value"),
                vat_type=d.get("vat_type"),
                vat_value=d.get("vat_value"),
                cash_amount=d.get("cash_amount", Decimal("0")),
                digital_amount=d.get("digital_amount", Decimal("0")),
                digital_provider=d.get("digital_provider", ""),
                tip_amount=d.get("tip_amount", Decimal("0")),
                record_due=d.get("record_due", False),
                customer_id=d.get("customer_id"),
                by=request.user,
            )
        except RoomServiceError as exc:
            return _service_error(exc)
        except billing_services.InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        return Response(StayInvoiceSerializer(invoice).data, status=status.HTTP_201_CREATED)


class StayInvoiceListView(APIView):
    """GET /api/rooms/invoices/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.view")
    ]

    def get(self, request):
        restaurant = _restaurant(request)
        qs = (
            StayInvoice.objects.filter(restaurant=restaurant)
            .select_related("settled_by")
            .prefetch_related("lines")[:100]
        )
        return Response(StayInvoiceSerializer(qs, many=True).data)


class StayInvoiceDetailView(APIView):
    """GET /api/rooms/invoices/<id>/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.view")
    ]

    def get(self, request, pk):
        invoice = get_object_or_404(
            StayInvoice.objects.select_related("settled_by").prefetch_related("lines"),
            pk=pk,
            restaurant=_restaurant(request),
        )
        return Response(StayInvoiceSerializer(invoice).data)


class StayInvoiceReceiptView(APIView):
    """GET /api/rooms/invoices/<id>/receipt/"""

    permission_classes = [
        IsAuthenticated, HasRestaurantPermission("stays.view")
    ]

    def get(self, request, pk):
        invoice = get_object_or_404(
            StayInvoice.objects.select_related("restaurant").prefetch_related("lines"),
            pk=pk,
            restaurant=_restaurant(request),
        )
        return Response(
            {
                "printer_width": invoice.restaurant.printer_width,
                "invoice_text": build_invoice_text(invoice),
            }
        )
