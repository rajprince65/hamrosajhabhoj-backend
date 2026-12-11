from rest_framework import serializers

from orders.serializers import _ORDER_TYPE_TO_WIRE

from .models import AdjustmentType, Bill, Customer


def _money(**kwargs):
    # coerce_to_string=False -> plain JSON numbers, so the frontend doesn't
    # have to parse "125.00" strings.
    kwargs.setdefault("read_only", True)
    return serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=False, **kwargs)


# ─── Customers ──────────────────────────────────────────────────────────────


class CustomerSerializer(serializers.ModelSerializer):
    """Doubles as input (Add Customer popup / POST) and output (search
    results, and nested on a saved Bill)."""

    fullName = serializers.CharField(source="full_name")
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)

    class Meta:
        model = Customer
        fields = ["id", "fullName", "phone", "address", "createdAt"]
        read_only_fields = ["id", "createdAt"]
        extra_kwargs = {
            "phone": {"required": False, "allow_blank": True},
            "address": {"required": False, "allow_blank": True},
        }


# ─── Digital payment options (Digital/QR dropdown) ─────────────────────────


class DigitalPaymentOptionSerializer(serializers.Serializer):
    """One row of resturents.BankQrCode, reshaped for BillingModal's
    Digital/QR dropdown: a name to show/send as `digitalProvider`, and the
    QR image so the cashier can display it to the customer to scan."""

    id = serializers.IntegerField()
    bankName = serializers.CharField(source="bank_name")
    qrImage = serializers.SerializerMethodField()

    def get_qrImage(self, obj) -> str | None:
        if not obj.qr_image:
            return None
        request = self.context.get("request")
        url = obj.qr_image.url
        return request.build_absolute_uri(url) if request else url


# ─── Output: bill lines / totals ───────────────────────────────────────────


class BillLineSerializer(serializers.Serializer):
    """Works for both BillLine rows and services.BillLineData (preview)."""

    # Only set on a preview's BillLineData (not stored on saved BillLine rows
    # — see the model's docstring on why bill lines don't keep an item FK).
    itemId = serializers.SerializerMethodField()
    name = serializers.CharField(read_only=True)
    variantName = serializers.CharField(source="variant_name", read_only=True)
    quantity = serializers.IntegerField(read_only=True)
    unitPrice = _money(source="unit_price")
    discountAmount = _money(source="discount_amount")
    serviceChargeAmount = _money(source="service_charge_amount")
    vatAmount = _money(source="vat_amount")
    returnedQty = serializers.IntegerField(source="returned_quantity", read_only=True)
    returnedAmount = _money(source="returned_amount")
    lineTotal = _money(source="line_total")
    # Packaging breakdown: per-unit cost and packaging_cost x billed qty
    # (0 on dine-in lines). Not included in lineTotal.
    packagingCost = _money(source="packaging_cost")
    packagingAmount = _money(source="packaging_amount")
    # Which mode this line was ordered under ("Dine-In" / "Takeaway" /
    # "Delivery"). Bills settled before BillLine.order_type existed have it
    # blank, so fall back to the bill's primary type.
    orderType = serializers.SerializerMethodField()

    def get_itemId(self, obj) -> int | None:
        return getattr(obj, "order_item_id", None)

    def get_orderType(self, obj) -> str:
        value = getattr(obj, "order_type", "") or getattr(getattr(obj, "bill", None), "order_type", "")
        return _ORDER_TYPE_TO_WIRE.get(value, value)


class BillTotalsSerializer(serializers.Serializer):
    """Preview response — services.BillTotals. Same shape as a saved Bill's
    money fields, so the modal renders both with the same code."""

    lines = BillLineSerializer(many=True, read_only=True)
    subtotal = _money()

    discountType = serializers.CharField(source="discount_type", read_only=True)
    discountValue = _money(source="discount_value")
    discountAmount = _money(source="discount_amount")

    serviceChargeType = serializers.CharField(source="service_charge_type", read_only=True)
    serviceChargeValue = _money(source="service_charge_value")
    serviceChargeAmount = _money(source="service_charge_amount")

    vatType = serializers.CharField(source="vat_type", read_only=True)
    vatValue = _money(source="vat_value")
    vatAmount = _money(source="vat_amount")

    # Takeaway/Delivery packaging, computed server-side in build_totals.
    packagingChargeAmount = _money(source="packaging_charge_amount")
    deliveryChargeName = serializers.CharField(source="delivery_charge_name", read_only=True)
    deliveryChargeAmount = _money(source="delivery_charge_amount")
    # Time-based table charge (hourly rate x time on the table, half-hour
    # blocks rounded down) — 0 for a normal table or a non-dine-in order.
    # Always server-computed, same as packaging/delivery: a client can't set
    # this.
    tableChargeAmount = _money(source="table_charge_amount")
    tableBilledMinutes = serializers.IntegerField(source="table_billed_minutes", read_only=True)

    grandTotal = _money(source="grand_total")


class BillSerializer(serializers.ModelSerializer):
    billNo = serializers.IntegerField(source="bill_no", read_only=True)
    orderId = serializers.UUIDField(source="order_id", read_only=True, allow_null=True)
    orderNo = serializers.IntegerField(source="order_no", read_only=True)
    orderType = serializers.SerializerMethodField()
    tableName = serializers.CharField(source="table_name", read_only=True)
    orderCode = serializers.CharField(source="order_code", read_only=True)
    note = serializers.CharField(read_only=True)
    lines = BillLineSerializer(many=True, read_only=True)
    customer = CustomerSerializer(read_only=True, allow_null=True)

    subtotal = _money()
    discountType = serializers.CharField(source="discount_type", read_only=True)
    discountValue = _money(source="discount_value")
    discountAmount = _money(source="discount_amount")
    serviceChargeType = serializers.CharField(source="service_charge_type", read_only=True)
    serviceChargeValue = _money(source="service_charge_value")
    serviceChargeAmount = _money(source="service_charge_amount")
    vatType = serializers.CharField(source="vat_type", read_only=True)
    vatValue = _money(source="vat_value")
    vatAmount = _money(source="vat_amount")
    packagingChargeAmount = _money(source="packaging_charge_amount")
    deliveryChargeName = serializers.CharField(source="delivery_charge_name", read_only=True)
    deliveryChargeAmount = _money(source="delivery_charge_amount")
    # Time-based table charge frozen on this bill at settle time.
    tableChargeAmount = _money(source="table_charge_amount")
    tableBilledMinutes = serializers.IntegerField(source="table_billed_minutes", read_only=True)
    grandTotal = _money(source="grand_total")

    tipAmount = _money(source="tip_amount")
    cashAmount = _money(source="cash_amount")
    digitalAmount = _money(source="digital_amount")
    digitalProvider = serializers.CharField(source="digital_provider", read_only=True)
    changeReturned = _money(source="change_returned")
    dueAmount = _money(source="due_amount")

    settledBy = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)

    class Meta:
        model = Bill
        fields = [
            "id", "billNo", "orderId", "orderNo", "orderType", "tableName", "orderCode", "note", "lines", "customer",
            "subtotal",
            "discountType", "discountValue", "discountAmount",
            "serviceChargeType", "serviceChargeValue", "serviceChargeAmount",
            "vatType", "vatValue", "vatAmount",
            "packagingChargeAmount",
            "deliveryChargeName", "deliveryChargeAmount",
            "tableChargeAmount", "tableBilledMinutes",
            "grandTotal",
            "tipAmount", "cashAmount", "digitalAmount", "digitalProvider", "changeReturned", "dueAmount",
            "settledBy", "createdAt",
        ]

    def get_orderType(self, obj: Bill) -> str:
        return _ORDER_TYPE_TO_WIRE.get(obj.order_type, obj.order_type)

    def get_settledBy(self, obj: Bill) -> str:
        if not obj.settled_by:
            return ""
        return obj.settled_by.get_full_name() or obj.settled_by.get_username()


# ─── Input ──────────────────────────────────────────────────────────────────
#
# Note: the frontend still sends `packagingChargeAmount` in these bodies, but
# it is deliberately NOT declared here — DRF ignores unknown fields, and the
# server always recomputes packaging itself (services.build_totals) so a
# client can't under- or over-charge. The table charge works the same way:
# it is never accepted from the client, only ever read from the order.


class BillLineAdjustmentInputSerializer(serializers.Serializer):
    """One row's DISC/SVC/VAT/Returned column values, keyed by OrderItem id."""

    itemId = serializers.IntegerField()
    discountAmount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)
    serviceChargeAmount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)
    vatAmount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)
    # How many units of this line the customer is returning. Whole units
    # only (you can't return half a burger); validated against what's
    # actually billable on the line in services.build_totals.
    returnedQty = serializers.IntegerField(min_value=0, default=0)


class BillAdjustmentsInputSerializer(serializers.Serializer):
    """POST body for the preview endpoint, and the shared base of the settle
    endpoint's body: the overall Discount / Service Charge / VAT boxes plus
    each item's own DISC/SVC/VAT/Returned."""

    discountType = serializers.ChoiceField(choices=AdjustmentType.choices, default=AdjustmentType.AMOUNT)
    discountValue = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)

    serviceChargeType = serializers.ChoiceField(choices=AdjustmentType.choices, default=AdjustmentType.AMOUNT)
    serviceChargeValue = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)

    vatType = serializers.ChoiceField(choices=AdjustmentType.choices, default=AdjustmentType.PERCENT)
    vatValue = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)

    lines = BillLineAdjustmentInputSerializer(many=True, required=False, default=list)


class BillSettleInputSerializer(BillAdjustmentsInputSerializer):
    """POST body for settling — everything above, plus the split payment and
    (optionally) which customer any unpaid balance should be saved against."""

    cashAmount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)
    digitalAmount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)
    digitalProvider = serializers.CharField(required=False, allow_blank=True, default="")
    tipAmount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)

    customerId = serializers.UUIDField(required=False, allow_null=True)
    # Inline "Add Customer" — used when the cashier fills the popup instead
    # of picking an existing customer from search.
    newCustomerFullName = serializers.CharField(required=False, allow_blank=True, default="")
    newCustomerPhone = serializers.CharField(required=False, allow_blank=True, default="")
    newCustomerAddress = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["digitalAmount"] > 0 and not attrs.get("digitalProvider"):
            raise serializers.ValidationError(
                {"digitalProvider": "Select a bank / provider for the digital amount."}
            )
        return attrs