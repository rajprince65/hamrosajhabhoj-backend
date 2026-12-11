from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from billing.models import Customer

from . import services
from .models import PaymentType, Supplier


def _money(**kwargs):
    # Plain JSON numbers (same convention as billing.serializers).
    kwargs.setdefault("read_only", True)
    return serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=False, **kwargs)


# ─── Output ─────────────────────────────────────────────────────────────────


class DueEntrySerializer(serializers.Serializer):
    """One row of the dashboard's `Transaction` type. Works for both entry
    models. `due` is negative for a payment."""

    id = serializers.UUIDField(read_only=True)
    date = serializers.DateField(read_only=True)
    billAmount = _money(source="bill_amount")
    paid = _money()
    due = _money()
    remarks = serializers.CharField(read_only=True)
    # Only meaningful on payments: "cash" / "online" ("" otherwise), and the
    # bank / wallet name for online ones.
    paymentType = serializers.CharField(source="payment_type", read_only=True)
    paymentProvider = serializers.CharField(source="payment_provider", read_only=True)


class _PartySerializer(serializers.ModelSerializer):
    """Shared shape of the dashboard's Customer / Supplier types. Doubles as
    input (create / edit) and output."""

    entity_label = "record"

    phone = serializers.CharField(max_length=30)
    address = serializers.CharField(required=False, allow_blank=True, default="")
    totalDue = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)

    def get_totalDue(self, obj) -> float:
        total = getattr(obj, "total_due", None)  # annotated by services.with_balance
        if total is None:
            total = services.balance_of(obj)
        return float(total)

    def validate_phone(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Phone is required.")
        if self.instance is not None and self.instance.phone == value:
            return value  # unchanged — don't re-check (legacy duplicates stay editable)
        request = self.context.get("request")
        if request is not None:
            clash = self.Meta.model.objects.filter(restaurant=request.user.restaurant, phone=value)
            if self.instance is not None:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError(f"A {self.entity_label} with this phone number already exists.")
        return value


class CustomerDueSerializer(_PartySerializer):
    entity_label = "customer"
    name = serializers.CharField(source="full_name", max_length=150)

    class Meta:
        model = Customer
        fields = ["id", "name", "phone", "address", "totalDue", "createdAt"]
        read_only_fields = ["id"]


class CustomerDueDetailSerializer(CustomerDueSerializer):
    transactions = DueEntrySerializer(source="due_entries", many=True, read_only=True)

    class Meta(CustomerDueSerializer.Meta):
        fields = CustomerDueSerializer.Meta.fields + ["transactions"]


class SupplierDueSerializer(_PartySerializer):
    entity_label = "supplier"
    name = serializers.CharField(max_length=150)

    class Meta:
        model = Supplier
        fields = ["id", "name", "phone", "address", "totalDue", "createdAt"]
        read_only_fields = ["id"]


class SupplierDueDetailSerializer(SupplierDueSerializer):
    transactions = DueEntrySerializer(source="due_entries", many=True, read_only=True)

    class Meta(SupplierDueSerializer.Meta):
        fields = SupplierDueSerializer.Meta.fields + ["transactions"]


# ─── Input ──────────────────────────────────────────────────────────────────


class _EntryInputSerializer(serializers.Serializer):
    date = serializers.DateField(required=False, default=timezone.localdate)
    remarks = serializers.CharField(required=False, allow_blank=True, default="", max_length=255)


class AddDueInputSerializer(_EntryInputSerializer):
    """Body of POST .../add-due/ — the dashboard's AddDueFormData."""

    billAmount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    paid = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.00"), default=Decimal("0.00"))

    def validate(self, attrs):
        if attrs["paid"] > attrs["billAmount"]:
            raise serializers.ValidationError({"paid": "Paid can't be more than the amount billed."})
        return attrs


class PayDueInputSerializer(_EntryInputSerializer):
    """Body of POST .../pay-due/ — the dashboard's PayDueFormData.

    `paymentType` is "cash" (default) or "online". For online, `bankId` must
    be one of the *current restaurant's* BankQrCode ids (the view passes the
    restaurant in the serializer context); its name is copied into
    `paymentProvider` in validated_data so the service can snapshot it."""

    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    paymentType = serializers.ChoiceField(choices=PaymentType.choices, default=PaymentType.CASH)
    bankId = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, attrs):
        attrs["paymentProvider"] = ""
        if attrs["paymentType"] == PaymentType.ONLINE:
            bank_id = attrs.get("bankId")
            if bank_id is None:
                raise serializers.ValidationError({"bankId": "Select a bank / wallet for the online payment."})
            restaurant = self.context.get("restaurant")
            bank = restaurant.bank_qr_codes.filter(pk=bank_id).first() if restaurant is not None else None
            if bank is None:
                raise serializers.ValidationError({"bankId": "That bank / wallet doesn't exist for this restaurant."})
            attrs["paymentProvider"] = bank.bank_name
        return attrs