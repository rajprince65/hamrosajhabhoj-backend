"""
Room app serializers — Phase 1.

Covers RoomSettings, RoomType, Room (with status log), and Guest.
"""
from rest_framework import serializers

from .models import Guest, IdType, RateMode, Room, RoomSettings, RoomStatus, RoomStatusLog, RoomType


# ── RoomSettings ─────────────────────────────────────────────────────────────

class RoomSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model  = RoomSettings
        fields = [
            "id",
            "hourly_min_hours",
            "hourly_grace_minutes",
            "default_checkout_time",
            "late_checkout_grace_minutes",
            "late_checkout_fee",
            "service_charge_type",
            "service_charge_value",
            "vat_type",
            "vat_value",
            "invoice_prefix",
            "updated_at",
        ]
        read_only_fields = ["id", "updated_at"]


# ── RoomType ─────────────────────────────────────────────────────────────────

class RoomTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model  = RoomType
        fields = [
            "id",
            "name",
            "description",
            "default_rate_mode",
            "daily_rate",
            "hourly_rate",
            "max_occupancy",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_name(self, value):
        return value.strip()

    def validate(self, attrs):
        mode = attrs.get("default_rate_mode") or (
            self.instance.default_rate_mode if self.instance else RateMode.DAILY
        )
        if mode == RateMode.DAILY and attrs.get("daily_rate", 0) == 0:
            if not self.instance or attrs.get("daily_rate") is not None:
                raise serializers.ValidationError(
                    {"daily_rate": "Daily rate is required when default rate mode is 'daily'."}
                )
        if mode == RateMode.HOURLY and attrs.get("hourly_rate", 0) == 0:
            if not self.instance or attrs.get("hourly_rate") is not None:
                raise serializers.ValidationError(
                    {"hourly_rate": "Hourly rate is required when default rate mode is 'hourly'."}
                )
        return attrs


# ── Room ─────────────────────────────────────────────────────────────────────

class RoomStatusLogSerializer(serializers.ModelSerializer):
    changed_by_name = serializers.SerializerMethodField()

    class Meta:
        model  = RoomStatusLog
        fields = [
            "id",
            "from_status",
            "to_status",
            "reason",
            "changed_by",
            "changed_by_name",
            "changed_at",
        ]
        read_only_fields = fields

    def get_changed_by_name(self, obj):
        if obj.changed_by:
            return obj.changed_by.get_full_name() or obj.changed_by.username
        return None


class RoomSerializer(serializers.ModelSerializer):
    room_type_name = serializers.SerializerMethodField()
    effective_daily_rate  = serializers.SerializerMethodField()
    effective_hourly_rate = serializers.SerializerMethodField()

    class Meta:
        model  = Room
        fields = [
            "id",
            "room_number",
            "room_type",
            "room_type_name",
            "description",
            "status",
            "daily_rate",
            "hourly_rate",
            "effective_daily_rate",
            "effective_hourly_rate",
            "floor_or_wing",
            "max_occupancy",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "room_type_name",
            "effective_daily_rate",
            "effective_hourly_rate",
            "created_at",
            "updated_at",
        ]

    def get_room_type_name(self, obj):
        if obj.room_type_id and obj.room_type:
            return obj.room_type.name
        return None

    def get_effective_daily_rate(self, obj):
        return str(obj.effective_daily_rate())

    def get_effective_hourly_rate(self, obj):
        return str(obj.effective_hourly_rate())

    def validate_room_number(self, value):
        return value.strip()

    def validate_room_type(self, value):
        """Ensure the room type belongs to the same restaurant (injected by the view)."""
        if value is None:
            return value
        restaurant = self.context.get("restaurant")
        if restaurant and value.restaurant_id != restaurant.id:
            raise serializers.ValidationError("Room type does not belong to this restaurant.")
        return value


class RoomStatusUpdateSerializer(serializers.Serializer):
    """Input for PATCH /rooms/{id}/status/"""
    status = serializers.ChoiceField(choices=RoomStatus.choices)
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")

    def validate_status(self, value):
        # Occupied is set only by check-in (service), not via this endpoint.
        if value == RoomStatus.OCCUPIED:
            raise serializers.ValidationError(
                "Cannot set a room to 'occupied' manually. Use the check-in flow."
            )
        return value


# ── Guest ─────────────────────────────────────────────────────────────────────

class GuestSerializer(serializers.ModelSerializer):
    class Meta:
        model  = Guest
        fields = [
            "id",
            "full_name",
            "phone",
            "email",
            "nationality",
            "address",
            "id_type",
            "id_number",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_full_name(self, value):
        return value.strip()

    def validate_phone(self, value):
        return value.strip()

    def to_internal_value(self, data):
        if isinstance(data, dict) and data.get("id_type"):
            alias = {"citizenship": "national_id", "license": "driving_lic"}
            raw = str(data["id_type"]).strip()
            if raw in alias:
                data = {**data, "id_type": alias[raw]}
        return super().to_internal_value(data)


# ─── Phase 2: ExtraService, Stay, Segment, Charge, Payment, Folio ────────────

from .models import (
    ChargeKind,
    ExtraService,
    PaymentMethod,
    Stay,
    StayCharge,
    StayPayment,
    StaySegment,
)


class ExtraServiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExtraService
        fields = [
            "id",
            "name",
            "default_price",
            "description",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_name(self, value):
        return value.strip()


class StaySegmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = StaySegment
        fields = [
            "id",
            "room",
            "room_number_snapshot",
            "rate_mode_snapshot",
            "rate_snapshot",
            "daily_cap_snapshot",
            "started_at",
            "ended_at",
        ]
        read_only_fields = fields


class StayChargeSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()
    voided_by_name = serializers.SerializerMethodField()

    class Meta:
        model = StayCharge
        fields = [
            "id",
            "kind",
            "description",
            "quantity",
            "unit_price",
            "amount",
            "extra_service",
            "order_id",
            "voided",
            "void_reason",
            "voided_by",
            "voided_by_name",
            "voided_at",
            "created_by",
            "created_by_name",
            "created_at",
        ]
        read_only_fields = fields

    def get_created_by_name(self, obj):
        if obj.created_by:
            return obj.created_by.get_full_name() or obj.created_by.username
        return None

    def get_voided_by_name(self, obj):
        if obj.voided_by:
            return obj.voided_by.get_full_name() or obj.voided_by.username
        return None


class StayPaymentSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.SerializerMethodField()

    class Meta:
        model = StayPayment
        fields = [
            "id",
            "amount",
            "method",
            "digital_provider",
            "reference",
            "note",
            "recorded_by",
            "recorded_by_name",
            "recorded_at",
        ]
        read_only_fields = fields

    def get_recorded_by_name(self, obj):
        if obj.recorded_by:
            return obj.recorded_by.get_full_name() or obj.recorded_by.username
        return None


class StaySerializer(serializers.ModelSerializer):
    guest_name = serializers.CharField(source="guest.full_name", read_only=True)
    guest_phone = serializers.CharField(source="guest.phone", read_only=True)
    additional_guests = GuestSerializer(many=True, read_only=True)
    segments = StaySegmentSerializer(many=True, read_only=True)
    current_room_number = serializers.SerializerMethodField()
    current_room_numbers = serializers.SerializerMethodField()
    taken_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Stay
        fields = [
            "id",
            "guest",
            "guest_name",
            "guest_phone",
            "additional_guests",
            "status",
            "rate_mode",
            "check_in_at",
            "expected_check_out_at",
            "check_out_at",
            "notes",
            "current_room_number",
            "current_room_numbers",
            "segments",
            "taken_by",
            "taken_by_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_current_room_number(self, obj):
        nums = [seg.room_number_snapshot for seg in obj.segments.all() if seg.ended_at is None]
        return ", ".join(dict.fromkeys(nums)) if nums else None

    def get_current_room_numbers(self, obj):
        return list(dict.fromkeys(
            seg.room_number_snapshot for seg in obj.segments.all() if seg.ended_at is None
        ))

    def get_taken_by_name(self, obj):
        if obj.taken_by:
            return obj.taken_by.get_full_name() or obj.taken_by.username
        return None


# ── Input Serializers ────────────────────────────────────────────────────────

class CheckInSerializer(serializers.Serializer):
    room_id = serializers.UUIDField()
    additional_room_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        help_text="Extra room UUIDs to include in this family/group stay.",
    )
    guest_id = serializers.UUIDField(required=False, allow_null=True)
    guest = GuestSerializer(required=False, allow_null=True)
    additional_guest_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list
    )
    additional_guests = GuestSerializer(many=True, required=False, default=list)
    rate_mode = serializers.ChoiceField(choices=RateMode.choices, required=False, allow_null=True)
    expected_check_out_at = serializers.DateTimeField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    advance_amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=0, min_value=0)
    advance_method = serializers.ChoiceField(choices=PaymentMethod.choices, required=False, default=PaymentMethod.CASH)
    advance_provider = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if not attrs.get("guest_id") and not attrs.get("guest"):
            raise serializers.ValidationError("Provide either guest_id or guest details.")
        primary = attrs.get("room_id")
        extras = attrs.get("additional_room_ids", [])
        if primary and str(primary) in [str(r) for r in extras]:
            raise serializers.ValidationError(
                {"additional_room_ids": "Primary room must not appear in additional_room_ids."}
            )
        if len(set(str(r) for r in extras)) != len(extras):
            raise serializers.ValidationError(
                {"additional_room_ids": "Duplicate room IDs in additional_room_ids."}
            )
        return attrs


class AddAdditionalGuestSerializer(serializers.Serializer):
    guest_id = serializers.UUIDField(required=False, allow_null=True)
    guest = GuestSerializer(required=False, allow_null=True)

    def validate(self, attrs):
        if not attrs.get("guest_id") and not attrs.get("guest"):
            raise serializers.ValidationError("Provide either guest_id or guest details.")
        return attrs


class ShiftRoomSerializer(serializers.Serializer):
    from_room_id = serializers.UUIDField(required=False, allow_null=True)
    new_room_id = serializers.UUIDField()
    rate_mode = serializers.ChoiceField(choices=RateMode.choices, required=False, allow_null=True)
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class ExtendStaySerializer(serializers.Serializer):
    expected_check_out_at = serializers.DateTimeField()


class AddChargeSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(
        choices=[ChargeKind.EXTRA, ChargeKind.ADJUSTMENT],
        default=ChargeKind.EXTRA,
    )
    extra_service_id = serializers.UUIDField(required=False, allow_null=True)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    quantity = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default=1)
    unit_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True)


class VoidChargeSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class RecordPaymentSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    method = serializers.ChoiceField(choices=PaymentMethod.choices, default=PaymentMethod.CASH)
    digital_provider = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    reference = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    note = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


# ── Folio Preview Output ─────────────────────────────────────────────────────

class SegmentPricingSerializer(serializers.Serializer):
    rate_mode = serializers.CharField()
    units = serializers.DecimalField(max_digits=8, decimal_places=2)
    unit_label = serializers.CharField()
    base_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    late_fee = serializers.DecimalField(max_digits=12, decimal_places=2)
    total_amount = serializers.DecimalField(max_digits=12, decimal_places=2)


class OpenSegmentPreviewSerializer(serializers.Serializer):
    segment_id = serializers.CharField()
    room_number = serializers.CharField()
    rate_mode = serializers.CharField()
    rate = serializers.DecimalField(max_digits=10, decimal_places=2)
    started_at = serializers.DateTimeField()
    as_of = serializers.DateTimeField()
    pricing = SegmentPricingSerializer()


class FolioPreviewSerializer(serializers.Serializer):
    stay_id = serializers.CharField()
    as_of = serializers.DateTimeField()
    charges = StayChargeSerializer(many=True)
    open_segments = OpenSegmentPreviewSerializer(many=True)
    payments = StayPaymentSerializer(many=True)
    room_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    food_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    extra_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    adjustment_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2)
    discount_type = serializers.CharField()
    discount_value = serializers.DecimalField(max_digits=12, decimal_places=2)
    discount_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    service_charge_type = serializers.CharField()
    service_charge_value = serializers.DecimalField(max_digits=12, decimal_places=2)
    service_charge_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    vat_type = serializers.CharField()
    vat_value = serializers.DecimalField(max_digits=12, decimal_places=2)
    vat_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    grand_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    payments_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    balance_due = serializers.DecimalField(max_digits=12, decimal_places=2)


# ─── Phase 3: Room Orders, Checkout & StayInvoice ────────────────────────────

from .models import StayInvoice, StayInvoiceLine, StayOrder


class StayOrderSerializer(serializers.ModelSerializer):
    order = serializers.SerializerMethodField()

    class Meta:
        model = StayOrder
        fields = ["id", "order_id", "order_no_snapshot", "room_number_snapshot", "posted_to_folio", "posted_at", "created_at", "order"]
        read_only_fields = fields

    def get_order(self, obj):
        order = self.context.get("orders_by_id", {}).get(str(obj.order_id))
        if order is None:
            return None
        from orders.serializers import OrderSerializer

        data = OrderSerializer(order, context=self.context).data
        for item, item_data in zip(order.items.all(), data["items"]):
            batches = list(item.batches.all())
            batch = batches[0] if batches else None
            item_data["orderedAt"] = batch.added_at if batch else order.created_at
        return data


class RoomOrderItemInputSerializer(serializers.Serializer):
    menuItemId = serializers.IntegerField()
    variantId = serializers.IntegerField(required=False, allow_null=True)
    addonIds = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    quantity = serializers.IntegerField(min_value=1, default=1)
    note = serializers.CharField(required=False, allow_blank=True, default="")


class RoomOrderCreateSerializer(serializers.Serializer):
    room_number = serializers.CharField(
        max_length=20,
        required=False,
        allow_blank=True,
        default="",
        help_text="Which room is ordering. Omit to use the primary (first checked-in) room.",
    )
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    items = RoomOrderItemInputSerializer(many=True)

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("At least one item is required.")
        return value


class AddRoomToStaySerializer(serializers.Serializer):
    """Input for POST /stays/<id>/add-room/"""
    room_id = serializers.UUIDField()
    rate_mode = serializers.ChoiceField(choices=RateMode.choices, required=False, allow_null=True)


class RemoveRoomFromStaySerializer(serializers.Serializer):
    """Input for POST /stays/<id>/remove-room/"""
    room_id = serializers.UUIDField()


class CheckOutSerializer(serializers.Serializer):
    discount_type = serializers.ChoiceField(choices=["amount", "percent"], required=False, default="amount")
    discount_value = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=0, min_value=0)
    service_charge_type = serializers.ChoiceField(choices=["amount", "percent"], required=False, allow_null=True)
    service_charge_value = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True, min_value=0)
    vat_type = serializers.ChoiceField(choices=["amount", "percent"], required=False, allow_null=True)
    vat_value = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True, min_value=0)
    cash_amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=0, min_value=0)
    digital_amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=0, min_value=0)
    digital_provider = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    tip_amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=0, min_value=0)
    record_due = serializers.BooleanField(required=False, default=True)
    customer_id = serializers.UUIDField(required=False, allow_null=True)


class StayInvoiceLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = StayInvoiceLine
        fields = ["id", "kind", "description", "quantity", "unit_price", "amount"]
        read_only_fields = fields


class StayInvoiceSerializer(serializers.ModelSerializer):
    lines = StayInvoiceLineSerializer(many=True, read_only=True)
    settled_by_name = serializers.SerializerMethodField()

    class Meta:
        model = StayInvoice
        fields = [
            "id",
            "stay",
            "invoice_no",
            "invoice_code",
            "guest_name_snapshot",
            "guest_phone_snapshot",
            "room_numbers_snapshot",
            "check_in_at",
            "check_out_at",
            "room_total",
            "food_total",
            "extra_total",
            "adjustment_total",
            "subtotal",
            "discount_type",
            "discount_value",
            "discount_amount",
            "service_charge_type",
            "service_charge_value",
            "service_charge_amount",
            "vat_type",
            "vat_value",
            "vat_amount",
            "grand_total",
            "advance_paid",
            "tip_amount",
            "cash_amount",
            "digital_amount",
            "digital_provider",
            "change_returned",
            "due_amount",
            "customer_id",
            "settled_by",
            "settled_by_name",
            "lines",
            "created_at",
        ]
        read_only_fields = fields

    def get_settled_by_name(self, obj):
        if obj.settled_by:
            return obj.settled_by.get_full_name() or obj.settled_by.username
        return None
