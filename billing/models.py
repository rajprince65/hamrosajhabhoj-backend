import uuid

from django.conf import settings
from django.db import models


class AdjustmentType(models.TextChoices):
    """Used for discount, service charge and VAT alike — each can be entered
    either as a flat amount or as a percentage of its base."""

    AMOUNT = "amount", "Amount"
    PERCENT = "percent", "Percent"


# Old name, kept as an alias so `from .models import DiscountType` (older
# call sites, migrations) still resolves.
DiscountType = AdjustmentType


class Customer(models.Model):
    """A restaurant's own registered customer. Created from BillingModal's
    "Add Customer" popup so a bill's unpaid balance can be saved against a
    name/phone instead of forcing the cashier to collect it in full."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey("resturents.Restaurant", related_name="customers", on_delete=models.CASCADE)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, blank=True, default="")
    address = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["full_name"]

    def __str__(self):
        return self.full_name


class BillCounter(models.Model):
    """One row per restaurant — same idea as orders.OrderCounter. `last_value`
    is incremented under select_for_update() (see services.next_bill_no) so
    every restaurant gets its own bill-number sequence."""

    restaurant = models.OneToOneField(
        "resturents.Restaurant", related_name="bill_counter", on_delete=models.CASCADE
    )
    last_value = models.PositiveIntegerField(default=0)


class Bill(models.Model):
    """The invoice created when an order is settled (services.settle_with_bill).

    A bill is a *frozen* record: every amount, rate and line is copied onto it
    at settle time, so later menu-price edits, VAT-rate changes or even the
    order being deleted never change what was actually charged. That's why
    `order` is SET_NULL and the order number / type / table name are
    snapshotted (same convention orders.Order uses for table_name).
    `order_code` and `note` are snapshotted for the same reason — the printed
    receipt (see printing.build_bill_text) needs both to stay identical on a
    reprint, even long after the source order is gone.

    Discount, service charge and VAT are each entered by the cashier — as a
    flat amount or a percent, see AdjustmentType — rather than pulled from a
    fixed settings.py rate. `subtotal` is the sum of the *lines'* totals,
    which already carry their own per-line discount/service-charge/VAT/return
    (see BillLine), so these three fields are the *overall*, on-top-of-
    subtotal adjustments the SUMMARY & PAYMENT panel shows.

    `packaging_charge_amount` is computed by the server (services.build_totals)
    from the Takeaway/Delivery lines' OrderItem.packaging_cost x billed qty.
    It is added on top of everything else, so it is not discounted,
    service-charged or taxed."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey("resturents.Restaurant", related_name="bills", on_delete=models.CASCADE)
    bill_no = models.PositiveIntegerField()

    order = models.OneToOneField(
        "orders.Order", null=True, blank=True, related_name="bill", on_delete=models.SET_NULL
    )
    order_no = models.PositiveIntegerField()
    order_type = models.CharField(max_length=10)  # orders.OrderType value, e.g. "dine_in"
    table_name = models.CharField(max_length=100, blank=True, default="")
    # Short receipt identifier shown on the printed bill, e.g.
    # "D-20260921-102551-17" — see services._order_code. Snapshotted at
    # settle time so it never changes on a reprint.
    order_code = models.CharField(max_length=40, blank=True, default="")
    # A free-text order note (e.g. "extra spicy") copied from the order at
    # settle time, if the order has one. Printed on the receipt when set.
    note = models.CharField(max_length=255, blank=True, default="")

    # Delivery details snapshotted from the order at settle time (only filled
    # when the bill has a delivery line), so the printed receipt can show them
    # even after the order is gone. Blank for dine-in / takeaway bills.
    delivery_customer_name = models.CharField(max_length=150, blank=True, default="")
    delivery_customer_phone = models.CharField(max_length=20, blank=True, default="")
    delivery_address = models.CharField(max_length=255, blank=True, default="")

    customer = models.ForeignKey(
        Customer, null=True, blank=True, related_name="bills", on_delete=models.SET_NULL
    )

    # subtotal = sum of line totals (each already net of that line's own
    # discount/service-charge/VAT/return — see BillLine.line_total).
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)

    discount_type = models.CharField(max_length=10, choices=AdjustmentType.choices, default=AdjustmentType.AMOUNT)
    discount_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)  # what the cashier typed
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)  # what it came to in money

    service_charge_type = models.CharField(max_length=10, choices=AdjustmentType.choices, default=AdjustmentType.AMOUNT)
    service_charge_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    service_charge_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    vat_type = models.CharField(max_length=10, choices=AdjustmentType.choices, default=AdjustmentType.PERCENT)
    vat_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    vat_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Takeaway/Delivery packaging: sum of OrderItem.packaging_cost x
    # (billable qty - returned qty) over the packed lines. Frozen at settle
    # time like every other amount here.
    packaging_charge_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # The delivery-fee tier picked when the order was placed
    # (orders.Order.delivery_charge_name/amount), snapshotted here at settle
    # time — same reasoning as every other frozen field on this model: a
    # later edit or deletion of the DeliveryCharge tier must never change
    # what an already-settled bill charged. Only non-zero while at least
    # one Delivery line is still actually being billed (see
    # services.build_totals) — if every delivery unit ends up cancelled or
    # returned, there's nothing left to deliver, so this drops to 0. Added
    # on top of everything else, like packaging_charge_amount: never
    # discounted, service-charged or taxed.
    delivery_charge_name = models.CharField(max_length=100, blank=True, default="")
    delivery_charge_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Time-based table charge (private cabin/VIP/pool table), computed at
    # settle time from the order's hourly rate and how long it sat on the
    # table — half-hour blocks, rounded down (see table_management.charging
    # and orders.Order.table_charge_until). 0 for a normal table or a
    # non-dine-in order. Added on top of everything else, just like
    # packaging_charge_amount / delivery_charge_amount: never discounted,
    # service-charged or taxed, and frozen here so a later change to the
    # table's rate never rewrites an already-settled bill.
    table_charge_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # The time that charge was based on (after rounding down to half-hours),
    # kept so the receipt can show e.g. "1h 30m".
    table_billed_minutes = models.PositiveIntegerField(default=0)

    # grand_total = (subtotal - discount_amount) + service_charge_amount
    #               + vat_amount + packaging_charge_amount + delivery_charge_amount
    #               + table_charge_amount
    grand_total = models.DecimalField(max_digits=12, decimal_places=2)

    # Split payment: any mix of cash and digital, plus a tip on top of the
    # bill and — if the two don't cover grand_total + tip — a due balance
    # saved against `customer` (see services.settle_with_bill).
    tip_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cash_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    digital_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    digital_provider = models.CharField(max_length=50, blank=True, default="")  # e.g. "eSewa", "Khalti"
    change_returned = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    due_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    settled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["restaurant", "bill_no"], name="unique_bill_no_per_restaurant")
        ]

    def __str__(self):
        return f"Bill #{self.bill_no} — Order #{self.order_no}"


class BillLine(models.Model):
    """One billed item line. Cancelled units are never copied here — only what
    the customer actually pays for. `unit_price` includes the line's addons.

    discount_amount / service_charge_amount / vat_amount are the per-item
    adjustments the cashier typed into the DISC/SVC/VAT columns of the bill
    table — flat money amounts, applied on top of `unit_price * quantity`.

    returned_quantity / returned_amount record the RETURNED column: how many
    units of this line the customer handed back at settle time, and what
    that came to in money (unit_price x returned_quantity). Returned units
    are pulled out of `quantity` before any of the maths below runs, so
    `quantity` here is always what was actually billed (original quantity
    minus returned_quantity), the same way it already excludes cancelled
    units:

        billed_qty = (original billable quantity) - returned_quantity
        line_total = (unit_price * billed_qty) - discount_amount
                     + service_charge_amount + vat_amount

    Packaging is NOT part of line_total — it is kept in packaging_cost /
    packaging_amount and summed at bill level (see Bill.packaging_charge_amount).
    """

    bill = models.ForeignKey(Bill, related_name="lines", on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    variant_name = models.CharField(max_length=100, blank=True, default="")
    # Which mode THIS line was ordered under (dine_in / takeaway / delivery),
    # copied from OrderItem.order_type at settle time. A bill can mix modes, so
    # sales-per-type reporting uses this instead of Bill.order_type (which is
    # only the primary label). Blank on bills settled before this field
    # existed — the serializer falls back to the bill's own order_type then.
    order_type = models.CharField(max_length=10, blank=True, default="")
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)

    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    service_charge_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    vat_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # How much of this line was returned by the customer at settle time.
    returned_quantity = models.PositiveIntegerField(default=0)
    returned_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Packaging breakdown for Takeaway/Delivery lines: per-unit cost and what it
    # came to (packaging_cost x quantity). 0 on dine-in lines. Kept OUT of
    # line_total; Bill.packaging_charge_amount is the sum of these.
    packaging_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    packaging_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    line_total = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.name} x{self.quantity}"