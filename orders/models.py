import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models

from table_management.charging import table_usage_charge


class OrderType(models.TextChoices):
    DINE_IN = "dine_in", "Dine-In"
    TAKEAWAY = "takeaway", "Takeaway"
    DELIVERY = "delivery", "Delivery"
    ROOM = "room", "Room Service"


# A checkout can mix modes (dine-in + takeaway + delivery on one bill). The
# order keeps a single "primary" order_type — the first of these that any of
# its lines uses — for places that need one label (card colour, KOT code,
# bill snapshot). The full picture is Order.order_types / OrderItem.order_type.
ORDER_TYPE_PRIORITY = (OrderType.DINE_IN, OrderType.DELIVERY, OrderType.TAKEAWAY, OrderType.ROOM)


class OrderStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SERVED = "served", "Served"
    SETTLED = "settled", "Settled"


class OrderCounter(models.Model):
    """One row per restaurant. `last_value` is incremented under
    select_for_update() (see services.next_order_no) to hand out
    restaurant-scoped, gapless-ish order numbers — a plain AutoField won't
    do here since order_no needs to be its own small sequence per
    restaurant (matching what OrderFood.tsx / Orderdetailscard.tsx expect
    as `order.orderNo`), not a global row id."""

    restaurant = models.OneToOneField(
        "resturents.Restaurant", related_name="order_counter", on_delete=models.CASCADE
    )
    last_value = models.PositiveIntegerField(default=0)


class Order(models.Model):
    """Corresponds to `Order` in Orderdetailscard.tsx. Owns pricing,
    status and the order lifecycle end-to-end — inventory only ever sees
    this order's id/item id as loose cross-reference UUIDs (see
    inventory.services.record_consumption's docstring), never a FK back
    into this table."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey("resturents.Restaurant", related_name="orders", on_delete=models.CASCADE)
    order_no = models.PositiveIntegerField()
    # PRIMARY type only (see ORDER_TYPE_PRIORITY) — an order can hold lines of
    # several types; each line's own mode is OrderItem.order_type.
    order_type = models.CharField(max_length=10, choices=OrderType.choices)
    status = models.CharField(max_length=10, choices=OrderStatus.choices, default=OrderStatus.PENDING)

    # Dine-in only. No branch concept in this project (see menu/table
    # docstrings) — a table is scoped through floor.restaurant, same as
    # table_management.Table itself. SET_NULL rather than PROTECT/CASCADE so deleting
    # a table later doesn't take historical orders down with it; table_name
    # is a snapshot for exactly that reason (ticket/card still shows a name
    # even after the table is renamed or removed).
    table = models.ForeignKey(
        "table_management.Table", null=True, blank=True, related_name="orders", on_delete=models.SET_NULL
    )
    table_name = models.CharField(max_length=100, blank=True, default="")

    # ── Time-based table charge (private cabin / VIP / pool table) ──────────
    # Hourly rate snapshotted from table_management.Table.hourly_charge when
    # the order was placed on the table (or shifted onto it — see
    # services.shift_table). Same snapshot convention as table_name: changing
    # the table's rate later, or the table being deleted, must never change
    # what this order (or its bill) charges. 0 for a table with no hourly
    # charge, and always 0 for takeaway/delivery orders since those have no
    # table.
    table_hourly_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    # When the order started occupying its CURRENT table. Null means "use
    # created_at" (orders placed before this field existed, or never shifted).
    table_started_at = models.DateTimeField(null=True, blank=True)
    # Charge and billed minutes already earned on tables this order was
    # shifted AWAY from (see services.shift_table). Both stay 0 if the order
    # never moved. The current table's stretch is added on top by
    # table_charge_until().
    table_charge_accrued = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    table_minutes_accrued = models.PositiveIntegerField(default=0)

    # Delivery only.
    customer_name = models.CharField(max_length=150, blank=True, default="")
    customer_phone = models.CharField(max_length=20, blank=True, default="")
    delivery_address_line1 = models.CharField(max_length=255, blank=True, default="")
    delivery_charge_name = models.CharField(max_length=100, blank=True, default="")
    delivery_charge_amount = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    # Free-text order-level comment (Orderpannel.tsx's "Comment:" field).
    comment = models.CharField(max_length=500, blank=True, default="")

    taken_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    served_at = models.DateTimeField(null=True, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["restaurant", "order_no"], name="unique_order_no_per_restaurant")
        ]

    def __str__(self):
        return f"Order #{self.order_no} ({self.restaurant})"

    @property
    def order_types(self) -> list[str]:
        """Every mode used by this order's lines, in ORDER_TYPE_PRIORITY order.
        Uses `items.all()`, so it's free when items are prefetched."""
        present = {i.order_type for i in self.items.all()}
        return [t for t in ORDER_TYPE_PRIORITY if t in present]

    @property
    def total_price(self) -> Decimal:
        return sum((i.total_price for i in self.items.all()), Decimal("0"))

    def table_charge_until(self, ended_at):
        """(amount, billed_minutes) of table charge up to `ended_at`: what
        was already earned on earlier tables plus the current table's
        stretch, which is billed in half-hour blocks rounded down (see
        table_management.charging)."""
        amount, minutes = table_usage_charge(
            self.table_hourly_rate, self.table_started_at or self.created_at, ended_at
        )
        return self.table_charge_accrued + amount, self.table_minutes_accrued + minutes


class OrderItem(models.Model):
    """Corresponds to `OrderItem` in Orderdetailscard.tsx / the cart line
    (`OrderLine`) in OrderFood.tsx. `unit_price` and the `*_name` fields
    are snapshots taken at order time — deliberately, so a later menu price
    edit or item deletion never changes what an already-placed order
    totals or displays. Same snapshot convention inventory's
    ConsumptionRecord/Wastage already use for menu_item_name/variant_name."""

    order = models.ForeignKey(Order, related_name="items", on_delete=models.CASCADE)

    menu_item = models.ForeignKey(
        "menu.MenuItem", null=True, related_name="order_items", on_delete=models.SET_NULL
    )
    menu_item_name = models.CharField(max_length=150)
    variant = models.ForeignKey(
        "menu.MenuItemVariant", null=True, blank=True, related_name="order_items", on_delete=models.SET_NULL
    )
    variant_name = models.CharField(max_length=100, blank=True, default="")

    # How THIS line is fulfilled. One order can mix modes: the table (dine-in
    # lines) and delivery address (delivery lines) live on the Order; takeaway
    # lines need neither.
    order_type = models.CharField(max_length=10, choices=OrderType.choices, default=OrderType.DINE_IN)

    # The item's effective per-unit price at order time: the variant's
    # absolute price if one was picked, else the menu item's base_price.
    # Does NOT include addons — those are summed separately (see
    # total_price) so an addon price change never alters this snapshot.
    unit_price = models.DecimalField(max_digits=8, decimal_places=2)
    # Snapshot of the menu item's packaging cost at order time. Only ever
    # non-zero for takeaway/delivery lines — see
    # orders.services._create_order_item, which decides whether to pull it
    # from the menu item or leave it at 0 (dine-in food isn't packed).
    packaging_cost = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    quantity = models.PositiveIntegerField(default=1)
    note = models.CharField(max_length=255, blank=True, default="")

    # Per-line fulfilment, driven by Orderdetailscard's Pending popup
    # (services.update_item_fulfilment). Invariant, enforced in that service:
    #   served_quantity + cancelled_quantity <= quantity
    # Whatever is left is still pending in the kitchen. Cancelled units are
    # not billed (see billable_quantity / total_price).
    served_quantity = models.PositiveIntegerField(default=0)
    cancelled_quantity = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["id"]

    @property
    def remaining_quantity(self) -> int:
        return max(self.quantity - self.served_quantity - self.cancelled_quantity, 0)

    @property
    def billable_quantity(self) -> int:
        return max(self.quantity - self.cancelled_quantity, 0)

    @property
    def addon_total(self) -> Decimal:
        return sum((a.price for a in self.addons.all()), Decimal("0"))

    @property
    def total_price(self) -> Decimal:
        return (self.unit_price + self.addon_total + self.packaging_cost) * self.billable_quantity

    def __str__(self):
        return f"{self.menu_item_name} x{self.quantity}"


class OrderItemBatch(models.Model):
    """An addition of one menu item for one destination on an order."""

    order = models.ForeignKey(Order, related_name="item_batches", on_delete=models.CASCADE)
    order_item = models.ForeignKey(OrderItem, related_name="batches", on_delete=models.CASCADE)
    menu_item = models.ForeignKey("menu.MenuItem", null=True, on_delete=models.SET_NULL)
    variant = models.ForeignKey("menu.MenuItemVariant", null=True, blank=True, on_delete=models.SET_NULL)
    service_type = models.CharField(max_length=10, choices=OrderType.choices)
    added_at = models.DateTimeField()
    qty = models.PositiveIntegerField()
    served_qty = models.PositiveIntegerField(default=0)
    cancelled_qty = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["added_at", "id"]
        constraints = [
            models.CheckConstraint(condition=models.Q(served_qty__gte=0), name="batch_served_nonnegative"),
            models.CheckConstraint(condition=models.Q(cancelled_qty__gte=0), name="batch_cancelled_nonnegative"),
            models.CheckConstraint(condition=models.Q(served_qty__lte=models.F("qty") - models.F("cancelled_qty")), name="batch_fulfilment_within_qty"),
        ]

    @property
    def remaining_quantity(self):
        return self.qty - self.served_qty - self.cancelled_qty


class OrderItemAddon(models.Model):
    """One selected addon on an order line (OrderLine.addons in
    OrderFood.tsx/Orderpannel.tsx). `name`/`price` are snapshots for the
    same reason OrderItem's are — see its docstring."""

    order_item = models.ForeignKey(OrderItem, related_name="addons", on_delete=models.CASCADE)
    addon = models.ForeignKey(
        "menu.AddonOption", null=True, related_name="order_item_addons", on_delete=models.SET_NULL
    )
    name = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=8, decimal_places=2)

    def __str__(self):
        return self.name
