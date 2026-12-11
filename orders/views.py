from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasRestaurantPermission
from resturents.mixins import TenantScopedQuerysetMixin
from resturents.models import DeliveryCharge
from table_management.models import Table

from . import services
from .models import Order, OrderItemBatch, OrderStatus
from .serializers import (
    _ORDER_TYPE_FROM_WIRE,
    OrderAddItemsSerializer,
    OrderCreateSerializer,
    OrderItemsFulfilmentSerializer,
    OrderSerializer,
    TableShiftInputSerializer,
)
from menu.models import MenuItem, MenuItemVariant
from resturents.mixins import get_request_restaurant
from resturents.mixins import NoRestaurantContext
from rest_framework import serializers
from django.utils import timezone


def _table_occupied_response(exc: "services.TableOccupiedError") -> Response:
    # 409 without `shortfalls`, so orders.api.ts treats it as a plain
    # ApiError (message = detail) rather than an InsufficientStockError.
    # `code` lets the UI special-case it (e.g. send the user back to the
    # table picker).
    return Response({"detail": str(exc), "code": "table_occupied"}, status=status.HTTP_409_CONFLICT)


class OrderViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """GET /orders/ — list (filterable by orderType/status, matching
    Ticketpage.tsx's tabs; orderType matches any of an order's lines).
    POST /orders/ — place ONE order for the whole checkout; dine-in,
    takeaway and delivery lines can be mixed, each item carrying its own
    orderType (see OrderCreateSerializer's docstring). PATCH
    /orders/{id}/serve/, /shift-table/ — the status/table transitions
    Orderdetailscard.tsx's card buttons trigger. Settling is not here any
    more: it goes through the billing app (POST
    /billing/orders/{id}/settle/), which creates the bill. PATCH
    /orders/{id}/item-status/ — per-line served/cancelled quantities from
    Orderdetailscard's Pending popup (PendingItemsModal.tsx). DELETE
    /orders/{id}/ — Orderdetailscard.tsx's Delete-order confirm modal.

    A table can only have one open (pending/served) order at a time —
    POST and shift-table return 409 {detail, code: "table_occupied"} if the
    target table is already taken."""

    queryset = Order.objects.select_related("table").prefetch_related("items__addons", "items__batches")
    serializer_class = OrderSerializer
    # "delete" backs Orderdetailscard.tsx's Delete-order confirm modal
    # (OrdersPage.handleDelete -> orders.api.ts's deleteOrder -> DELETE
    # /orders/{id}/). Uses DRF's default ModelViewSet.destroy() — a hard
    # delete. Note: this does NOT reverse the inventory already deducted by
    # create_order()/record_consumption() for this order's lines — there is
    # no "restock on delete" logic in services.py yet, so deleting an order
    # currently leaves stock as-is. If that matters for your kitchen, add a
    # compensating restock step (or switch to a soft-cancel status) before
    # relying on this in production.
    http_method_names = ["get", "post", "patch", "delete", "head"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("orders.view")()]
        if self.action == "create":
            return [IsAuthenticated(), HasRestaurantPermission("orders.create")()]
        if self.action in ("serve", "add_items", "item_status", "shift_table_action"):
            return [IsAuthenticated(), HasRestaurantPermission("orders.update")()]
        if self.action == "destroy":
            return [IsAuthenticated(), HasRestaurantPermission("orders.delete")()]
        return [IsAuthenticated()]


    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        # Wire value is the "Dine-In"/"Takeaway"/"Delivery" the frontend's
        # tabs already use — reuse the serializer's own translation map
        # rather than duplicating it here.
        if order_type := params.get("orderType"):
            if order_type in _ORDER_TYPE_FROM_WIRE:
                # A mixed order shows up under every tab it has lines for.
                qs = qs.filter(items__order_type=_ORDER_TYPE_FROM_WIRE[order_type]).distinct()
        if status_filter := params.get("status"):
            qs = qs.filter(status=status_filter)
        return qs

    def create(self, request, *args, **kwargs):
        in_serializer = OrderCreateSerializer(data=request.data)
        in_serializer.is_valid(raise_exception=True)
        data = in_serializer.validated_data

        table = None
        restaurant = self._get_restaurant()
        if data.get("tableId"):
            table = get_object_or_404(Table, pk=data["tableId"], floor__restaurant=restaurant)

        try:
            delivery_charge = None
            if data.get("deliveryChargeId"):
                delivery_charge = get_object_or_404(
                    DeliveryCharge,
                    pk=data["deliveryChargeId"],
                    restaurant=restaurant,
                )
            order = services.create_order(
                restaurant=restaurant,
                items_payload=[
                    {
                        "order_type": i["orderType"],
                        "menu_item_id": i["menuItemId"],
                        "variant_id": i.get("variantId"),
                        "addon_ids": i.get("addonIds", []),
                        "quantity": i["quantity"],
                        "note": i.get("note", ""),
                    }
                    for i in data["items"]
                ],
                table=table,
                customer_name=data.get("customerName", ""),
                customer_phone=data.get("customerPhone", ""),
                delivery_address_line1=data.get("deliveryAddressLine1", ""),
                delivery_charge=delivery_charge,
                comment=data.get("comment", ""),
                taken_by=request.user,
            )
        except services.TableOccupiedError as exc:
            return _table_occupied_response(exc)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except services.InsufficientStockError as exc:
            # Same 409 + {detail, shortfalls} contract wastage's endpoint
            # already uses — wastageApi.ts's InsufficientStockError handling
            # on the frontend can be reused as-is for orders.
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["patch"], url_path="add-items")
    def add_items(self, request, pk=None):
        order = self.get_object()
        in_serializer = OrderAddItemsSerializer(data=request.data)
        in_serializer.is_valid(raise_exception=True)
        data = in_serializer.validated_data

        delivery_charge = None
        if data.get("deliveryChargeId"):
            delivery_charge = get_object_or_404(
                DeliveryCharge, pk=data["deliveryChargeId"], restaurant=order.restaurant
            )

        try:
            order = services.add_items_to_order(
                order=order,
                items_payload=[
                    {
                        "order_type": i["orderType"],
                        "menu_item_id": i["menuItemId"],
                        "variant_id": i.get("variantId"),
                        "addon_ids": i.get("addonIds", []),
                        "quantity": i["quantity"],
                        "note": i.get("note", ""),
                    }
                    for i in data["items"]
                ],
                taken_by=request.user,
                customer_name=data.get("customerName"),
                customer_phone=data.get("customerPhone"),
                delivery_address_line1=data.get("deliveryAddressLine1"),
                delivery_charge=delivery_charge,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except services.InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)

        return Response(OrderSerializer(order).data)


    @action(detail=True, methods=["patch"], url_path="item-status")
    def item_status(self, request, pk=None):
        order = self.get_object()
        in_serializer = OrderItemsFulfilmentSerializer(data=request.data)
        in_serializer.is_valid(raise_exception=True)

        try:
            order = services.update_item_fulfilment(
                order=order,
                updates=[
                    {
                        "item_id": row["itemId"],
                        "serve_qty": row["serveQty"],
                        "cancel_qty": row["cancelQty"],
                    }
                    for row in in_serializer.validated_data["items"]
                ],
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(OrderSerializer(order).data)

    @action(detail=True, methods=["patch"])
    def serve(self, request, pk=None):
        order = self.get_object()
        services.mark_served(order)
        return Response(OrderSerializer(order).data)

    @action(detail=True, methods=["patch"], url_path="shift-table")
    def shift_table_action(self, request, pk=None):
        order = self.get_object()
        in_serializer = TableShiftInputSerializer(data=request.data)
        in_serializer.is_valid(raise_exception=True)
        table = get_object_or_404(
            Table, pk=in_serializer.validated_data["tableId"], floor__restaurant=self._get_restaurant()
        )
        try:
            services.shift_table(order, table)
        except services.TableOccupiedError as exc:
            return _table_occupied_response(exc)
        return Response(OrderSerializer(order).data)


class FulfilmentEntrySerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    service_type = serializers.ChoiceField(choices=["dine_in", "takeaway", "delivery", "room"])
    qty = serializers.IntegerField()


class FulfilmentInputSerializer(serializers.Serializer):
    item = serializers.IntegerField(min_value=1)
    variant = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    action = serializers.ChoiceField(choices=["serve", "cancel"])
    entries = FulfilmentEntrySerializer(many=True, allow_empty=False)


class OrderFulfilmentView(APIView):
    """Item-and-variant kitchen fulfilment list and atomic serve/cancel API."""

    permission_classes = [IsAuthenticated]

    def get_permissions(self):
        permission = "orders.view" if self.request.method == "GET" else "orders.update"
        return [IsAuthenticated(), HasRestaurantPermission(permission)()]

    def _restaurant(self):
        restaurant = get_request_restaurant(self.request)
        if restaurant is None:
            raise NoRestaurantContext()
        return restaurant

    def _payload(self, item, variant, restaurant):
        batches = OrderItemBatch.objects.filter(
            menu_item=item, variant=variant, order__restaurant=restaurant,
            order__status__in=[OrderStatus.PENDING, OrderStatus.SERVED],
        ).select_related("order", "order__table", "order_item").order_by("order_id", "service_type", "added_at", "id")
        grouped = {}
        for batch in batches:
            order = batch.order
            key = (str(order.pk), batch.service_type)
            row = grouped.get(key)
            if row is None:
                row = grouped[key] = {
                    "row_key": f"{order.pk}:{batch.service_type}",
                    "order_id": str(order.pk), "order_no": f"#{order.order_no}",
                    "service_type": batch.service_type,
                    "table": ({"id": order.table_id, "name": order.table_name}
                              if batch.service_type == "dine_in" and order.table_id else
                              {"id": None, "name": order.table_name}
                              if batch.service_type == "room" else None),
                    "tag": "TA" if batch.service_type == "takeaway" else None,
                    "notes": [],
                    "first_added_at": batch.added_at, "last_added_at": batch.added_at,
                    "batches": [],
                }
            row["first_added_at"] = min(row["first_added_at"], batch.added_at)
            row["last_added_at"] = max(row["last_added_at"], batch.added_at)
            for note in (batch.order_item.note, order.comment):
                note = note.strip()
                if note and note not in row["notes"]:
                    row["notes"].append(note)
            row["batches"].append({
                "id": batch.pk, "added_at": batch.added_at, "qty": batch.qty,
                "served_qty": batch.served_qty, "cancelled_qty": batch.cancelled_qty,
            })
        return {
            "server_time": timezone.now(),
            "item": {"id": item.pk, "name": item.name, "variant": variant.name if variant else None},
            "orders": list(grouped.values()),
        }

    def get(self, request):
        restaurant = self._restaurant()
        try:
            item = MenuItem.objects.get(pk=request.query_params.get("item"), restaurant=restaurant)
            variant_id = request.query_params.get("variant")
            variant = MenuItemVariant.objects.get(pk=variant_id, menu_item=item) if variant_id else None
        except (MenuItem.DoesNotExist, MenuItemVariant.DoesNotExist, ValueError, TypeError):
            return Response({"detail": "Item or variant not found."}, status=404)
        return Response(self._payload(item, variant, restaurant))

    def post(self, request):
        restaurant = self._restaurant()
        incoming = FulfilmentInputSerializer(data=request.data)
        incoming.is_valid(raise_exception=True)
        data = incoming.validated_data
        try:
            item = MenuItem.objects.get(pk=data["item"], restaurant=restaurant)
            variant = MenuItemVariant.objects.get(pk=data["variant"], menu_item=item) if data.get("variant") else None
        except (MenuItem.DoesNotExist, MenuItemVariant.DoesNotExist):
            return Response({"detail": "Item or variant not found."}, status=404)
        order_ids = {entry["order_id"] for entry in data["entries"]}
        allowed_ids = set(Order.objects.filter(pk__in=order_ids, restaurant=restaurant).values_list("pk", flat=True))
        if allowed_ids != order_ids:
            return Response({"detail": "One or more orders were not found."}, status=404)
        try:
            services.fulfil_item_batches(
                menu_item_id=item.pk, variant_id=variant.pk if variant else None,
                entries=data["entries"], action=data["action"], restaurant=restaurant,
            )
        except services.BatchQuantityError as exc:
            return Response({"order_id": exc.order_id, "service_type": exc.service_type,
                             "error": "qty_exceeds_remaining", "remaining": exc.remaining}, status=400)
        return Response(self._payload(item, variant, restaurant))
