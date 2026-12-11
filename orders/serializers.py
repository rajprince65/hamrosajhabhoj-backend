from django.utils import timezone
from rest_framework import serializers

from .models import Order, OrderItem, OrderItemAddon, OrderStatus, OrderType

# Order.order_type is stored as dine_in/takeaway/delivery (valid Python
# identifiers, DB-friendly) but Orderdetailscard.tsx's OrderType is the
# literal union "Dine-In" | "Takeaway" | "Delivery" — these two maps are
# the single place that translation happens.
_ORDER_TYPE_TO_WIRE = {
    OrderType.DINE_IN: "Dine-In",
    OrderType.TAKEAWAY: "Takeaway",
    OrderType.DELIVERY: "Delivery",
    OrderType.ROOM: "Room",
}
_ORDER_TYPE_FROM_WIRE = {v: k for k, v in _ORDER_TYPE_TO_WIRE.items()}


# ─── Output (GET / after create-or-transition) ─────────────────────────────


class OrderItemAddonSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderItemAddon
        fields = ["id", "name", "price"]


class OrderItemSerializer(serializers.ModelSerializer):
    """Shape matches Orderdetailscard.tsx's `OrderItem` (id, name,
    quantity, price, note, servedQty, cancelledQty) plus `variantName`/
    `addons`/`totalPrice`, which that interface doesn't have yet but a
    ticket/kitchen view will eventually want.

    `totalPrice` excludes cancelled units (see OrderItem.total_price) and
    includes `packagingCost` for takeaway/delivery lines (0 otherwise —
    see OrderItem.packaging_cost's docstring).
    """

    name = serializers.CharField(source="menu_item_name", read_only=True)
    menuItemId = serializers.IntegerField(source="menu_item_id", read_only=True, allow_null=True)
    variantId = serializers.IntegerField(source="variant_id", read_only=True, allow_null=True)
    orderType = serializers.SerializerMethodField()
    variantName = serializers.CharField(source="variant_name", read_only=True)
    price = serializers.SerializerMethodField()
    packagingCost = serializers.DecimalField(source="packaging_cost", max_digits=8, decimal_places=2, read_only=True)
    servedQty = serializers.IntegerField(source="served_quantity", read_only=True)
    cancelledQty = serializers.IntegerField(source="cancelled_quantity", read_only=True)
    oldestRemainingAt = serializers.SerializerMethodField()
    addons = OrderItemAddonSerializer(many=True, read_only=True)
    totalPrice = serializers.DecimalField(source="total_price", max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = [
            "id", "name", "menuItemId", "variantId", "orderType", "variantName", "price", "packagingCost", "quantity",
            "servedQty", "cancelledQty", "oldestRemainingAt", "note", "addons", "totalPrice",
        ]

    def get_oldestRemainingAt(self, obj: OrderItem):
        return next(
            (
                batch.added_at
                for batch in obj.batches.all()
                if batch.qty - batch.served_qty - batch.cancelled_qty > 0
            ),
            None,
        )

    def get_orderType(self, obj: OrderItem) -> str:
        return _ORDER_TYPE_TO_WIRE[obj.order_type]

    def get_price(self, obj: OrderItem):
        # Effective per-unit price including addons — matches the flat
        # `price` field OrderItem already has on the frontend (no separate
        # addon breakdown is rendered there yet). Packaging cost is
        # deliberately kept OUT of this and exposed as its own
        # `packagingCost` field instead, so the UI can show it as a
        # distinct line ("+ packaging") rather than folding it silently
        # into the per-unit price.
        return obj.unit_price + obj.addon_total


class OrderSerializer(serializers.ModelSerializer):
    """Shape matches Orderdetailscard.tsx's `Order` (id, orderNo, tableName,
    orderType, takenBy, items, status) plus a few extra read fields
    (comment/delivery address/timestamps) the ticket view will want.

    `tableId` (order.table_id) is included alongside `tableName` so the
    frontend can identify the order's *current* table unambiguously — table
    *names* are only unique within one floor (see floors.Table.clean()), so
    two different floors can each have a "Table 3"; matching by name alone
    (as Orderdetailscard.tsx's TableShiftModal used to) mismatches whenever
    that happens. `tableId` is null for takeaway/delivery orders, and can
    also go null if the table was later deleted (table is SET_NULL) — the
    frontend falls back to a name-based guess in that edge case.

    `tableHourlyRate` is the per-hour rate snapshotted from the table when
    the order was placed on it (0 for a normal table, always 0 for takeaway/
    delivery). `tableChargeAmount` is the table charge earned so far — hourly
    rate x time on the table, in half-hour blocks rounded down — and keeps
    growing while the order is open, then stops at settle time. It's shown
    mainly so the order/ticket view can flag a chargeable table;
    billing.Bill.table_charge_amount is the frozen figure actually charged
    on the bill.
    """

    orderNo = serializers.IntegerField(source="order_no", read_only=True)
    # Primary type (one label for card colour etc.) + every mode the order's
    # lines use. A single-mode order has orderTypes == [orderType].
    orderType = serializers.SerializerMethodField()
    orderTypes = serializers.SerializerMethodField()
    tableId = serializers.IntegerField(source="table_id", read_only=True, allow_null=True)
    tableName = serializers.CharField(source="table_name", read_only=True)
    tableHourlyRate = serializers.DecimalField(
        source="table_hourly_rate", max_digits=10, decimal_places=2, read_only=True, coerce_to_string=False
    )
    tableChargeAmount = serializers.SerializerMethodField()
    takenBy = serializers.SerializerMethodField()
    items = OrderItemSerializer(many=True, read_only=True)
    customerName = serializers.CharField(source="customer_name", read_only=True)
    customerPhone = serializers.CharField(source="customer_phone", read_only=True)
    deliveryAddressLine1 = serializers.CharField(source="delivery_address_line1", read_only=True)
    totalPrice = serializers.DecimalField(source="total_price", max_digits=10, decimal_places=2, read_only=True)
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)

    class Meta:
        model = Order
        fields = [
            "id", "orderNo", "tableId", "tableName", "tableHourlyRate", "tableChargeAmount", "orderType",
            "orderTypes", "takenBy", "items", "status", "comment", "customerName", "customerPhone",
            "deliveryAddressLine1", "totalPrice", "createdAt",
        ]

    def get_orderType(self, obj: Order) -> str:
        return _ORDER_TYPE_TO_WIRE[obj.order_type]

    def get_orderTypes(self, obj: Order) -> list[str]:
        return [_ORDER_TYPE_TO_WIRE[t] for t in obj.order_types]

    def get_tableChargeAmount(self, obj: Order) -> float:
        # Running table charge so far; frozen at the settle time once settled.
        if obj.status == OrderStatus.SETTLED and obj.settled_at:
            ended_at = obj.settled_at
        else:
            ended_at = timezone.now()
        amount, _ = obj.table_charge_until(ended_at)
        return float(amount)

    def get_takenBy(self, obj: Order) -> str:
        if not obj.taken_by:
            return ""
        return obj.taken_by.get_full_name() or obj.taken_by.get_username()


# ─── Input (POST /orders/) ──────────────────────────────────────────────────


class OrderItemAddonInputSerializer(serializers.Serializer):
    addonId = serializers.IntegerField()


class OrderItemInputSerializer(serializers.Serializer):
    """One row of OrderFood.tsx's cart (`OrderLine`), translated: size/
    sizeExtra on the frontend map onto picking a MenuItemVariant here
    (see OrderFood.tsx's toUiMenuItem — sizes ARE the backend's variants,
    expressed as a price delta client-side), and `addons` map onto
    AddonOption ids."""

    menuItemId = serializers.IntegerField()
    variantId = serializers.IntegerField(required=False, allow_null=True)
    addonIds = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    quantity = serializers.IntegerField(min_value=1, default=1)
    note = serializers.CharField(required=False, allow_blank=True, default="")
    # Which mode THIS line is for — one checkout can mix all three.
    orderType = serializers.ChoiceField(choices=list(_ORDER_TYPE_FROM_WIRE))

    def validate_orderType(self, value):
        return _ORDER_TYPE_FROM_WIRE[value]


class OrderCreateSerializer(serializers.Serializer):
    """POST body for placing an order — ONE call per checkout, however many
    modes the cart mixes. Each item carries its own `orderType`; the table is
    needed if any item is dine-in, the delivery address if any is delivery
    (OrderFood.tsx's needsTable / needsDeliveryAddress guards, enforced here
    too so a client can't bypass them)."""

    tableId = serializers.IntegerField(required=False, allow_null=True)
    customerName = serializers.CharField(required=False, allow_blank=True, default="")
    customerPhone = serializers.CharField(required=False, allow_blank=True, default="")
    deliveryAddressLine1 = serializers.CharField(required=False, allow_blank=True, default="")
    deliveryChargeId = serializers.IntegerField(required=False, allow_null=True, default=None)
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    items = OrderItemInputSerializer(many=True)

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("At least one item is required.")
        return value

    def validate(self, attrs):
        modes = {row["orderType"] for row in attrs["items"]}
        if OrderType.ROOM in modes:
            raise serializers.ValidationError(
                {"items": "Room orders must be placed through the room stay endpoint."}
            )
        if OrderType.DINE_IN in modes and not attrs.get("tableId"):
            raise serializers.ValidationError({"tableId": "A table is required for dine-in items."})
        if OrderType.DELIVERY in modes:
            name, phone = attrs.get("customerName", ""), attrs.get("customerPhone", "")
            line1 = attrs.get("deliveryAddressLine1", "")
            if not name.strip():
                raise serializers.ValidationError({"customerName": "A name is required for delivery items."})
            if len(phone.strip()) < 7:
                raise serializers.ValidationError({"customerPhone": "A valid phone number is required for delivery items."})
            if len(line1.strip()) < 4:
                raise serializers.ValidationError("A delivery address is required for delivery items.")
        return attrs


class OrderAddItemsSerializer(serializers.Serializer):
    """PATCH body for adding more lines to an existing order."""

    items = OrderItemInputSerializer(many=True)
    customerName = serializers.CharField(required=False, allow_blank=True)
    customerPhone = serializers.CharField(required=False, allow_blank=True)
    deliveryAddressLine1 = serializers.CharField(required=False, allow_blank=True)
    deliveryChargeId = serializers.IntegerField(required=False, allow_null=True)

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("At least one item is required.")
        return value

    def validate(self, attrs):
        modes = {row["orderType"] for row in attrs["items"]}
        if OrderType.ROOM in modes:
            raise serializers.ValidationError(
                {"items": "Room items must be added through the room stay endpoint."}
            )
        if OrderType.DELIVERY in modes:
            if len(attrs.get("customerName", "").strip()) < 2:
                raise serializers.ValidationError({"customerName": "A name is required for delivery items."})
            if len(attrs.get("customerPhone", "").strip()) < 7:
                raise serializers.ValidationError({"customerPhone": "A valid phone number is required for delivery items."})
            if len(attrs.get("deliveryAddressLine1", "").strip()) < 4:
                raise serializers.ValidationError({"deliveryAddressLine1": "A delivery address is required for delivery items."})
        return attrs


# ─── Item fulfilment (PATCH /orders/{id}/item-status/) ────────────────────


class OrderItemFulfilmentInputSerializer(serializers.Serializer):
    """One line from PendingItemsModal: how many *more* units to mark served
    and/or cancelled now (increments, not totals)."""

    itemId = serializers.IntegerField()
    serveQty = serializers.IntegerField(min_value=0, default=0)
    cancelQty = serializers.IntegerField(min_value=0, default=0)


class OrderItemsFulfilmentSerializer(serializers.Serializer):
    items = OrderItemFulfilmentInputSerializer(many=True)

    def validate_items(self, value):
        if not any(row["serveQty"] or row["cancelQty"] for row in value):
            raise serializers.ValidationError("Choose at least one item to serve or cancel.")
        return value


# ─── Table shift ─────────────────────────────────────────────────────────

class TableShiftInputSerializer(serializers.Serializer):
    tableId = serializers.IntegerField()
