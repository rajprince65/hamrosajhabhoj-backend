import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class StockUnit(models.TextChoices):
    KG = "kg", "kg"
    G = "g", "g"
    L = "L", "L"
    ML = "ml", "ml"
    PCS = "pcs", "pcs"
    DOZEN = "dozen", "dozen"
    BAG = "bag", "bag"


class LogType(models.TextChoices):
    SALE = "sale", "Sale"
    MANUAL_ADD = "manual_add", "Manual Add"
    MANUAL_REMOVE = "manual_remove", "Manual Remove"
    RESTOCK = "restock", "Restock"
    WASTE = "waste", "Waste"
    ADJUSTMENT = "adjustment", "Stock Adjustment"


class VarianceReason(models.TextChoices):
    PREP_LOSS = "prep_loss", "Preparation Loss"
    SPILLAGE = "spillage", "Spillage"
    DAMAGE = "damage", "Damage"
    EXPIRED = "expired", "Expired"
    UNRECORDED_WASTAGE = "unrecorded_wastage", "Unrecorded Wastage"
    COUNTING_ERROR = "counting_error", "Counting Error"
    OTHER = "other", "Other"


class StockCountStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    CONFIRMED = "confirmed", "Confirmed"


class StockCategory(models.Model):
    """Dynamic, per-restaurant — same shape as menu.Category."""

    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="stock_categories", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "stock categories"
        constraints = [
            models.UniqueConstraint(
                "restaurant", models.functions.Lower("name"), name="unique_stock_category_name_per_restaurant"
            )
        ]

    def __str__(self):
        return self.name

    def clean(self):
        qs = StockCategory.objects.filter(name__iexact=self.name, restaurant=self.restaurant)
        if self.pk:
            qs = qs.exclude(pk=self.pk)
        if qs.exists():
            raise ValidationError({"name": "Category already exists"})


class StockItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey("resturents.Restaurant", related_name="stock_items", on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    unit = models.CharField(max_length=10, choices=StockUnit.choices)
    threshold = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    medium_threshold = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    cost_per_unit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    category = models.ForeignKey(StockCategory, related_name="stock_items", on_delete=models.PROTECT)
    supplier = models.CharField(max_length=200, blank=True, default="")
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(medium_threshold__gt=models.F("threshold")),
                name="medium_threshold_above_threshold",
            )
        ]

    def __str__(self):
        return self.name


class StockBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stock_item = models.ForeignKey(StockItem, related_name="batches", on_delete=models.CASCADE)
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    expiry_date = models.DateField(null=True, blank=True)
    arrival_date = models.DateTimeField(default=timezone.now)
    cost_per_unit = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["arrival_date"]  # FIFO


class MenuItemIngredient(models.Model):
    """The base recipe for a menu item. Deducted whenever the base item —
    or a variant with no override below — is sold."""
    menu_item = models.ForeignKey("menu.MenuItem", related_name="ingredients", on_delete=models.CASCADE)
    stock_item = models.ForeignKey(StockItem, related_name="used_in_menu_items", on_delete=models.PROTECT)
    quantity_required = models.DecimalField(max_digits=12, decimal_places=3)  # per 1 unit sold
    # The unit `quantity_required` is expressed in on the recipe card. Not
    # necessarily the same as stock_item.unit — a recipe can be written as
    # "150 g" of something that's stocked in kg. Must be dimensionally
    # compatible with stock_item.unit (see unit_conversion.units_compatible);
    # deduct_stock()/record_consumption() convert into stock_item.unit
    # before touching batches.
    unit = models.CharField(max_length=10, choices=StockUnit.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["menu_item", "stock_item"], name="unique_ingredient_per_menu_item")
        ]


class MenuItemVariantIngredient(models.Model):
    """Optional recipe override for one variant. Empty = inherit the
    parent MenuItem's recipe when that variant is sold."""
    variant = models.ForeignKey("menu.MenuItemVariant", related_name="ingredients", on_delete=models.CASCADE)
    stock_item = models.ForeignKey(StockItem, related_name="used_in_variants", on_delete=models.PROTECT)
    quantity_required = models.DecimalField(max_digits=12, decimal_places=3)
    # Same deal as MenuItemIngredient.unit above.
    unit = models.CharField(max_length=10, choices=StockUnit.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["variant", "stock_item"], name="unique_ingredient_per_variant")
        ]


class ConsumptionRecord(models.Model):
    """The inventory-side record of ingredient consumption triggered by a
    sale. This is NOT the sale itself — order lifecycle, pricing, revenue,
    discounts, tax, payment, etc. belong to the `orders` app, which is the
    single source of truth for "what was sold". Inventory only cares about
    "what ingredients moved and why", so no revenue field lives here.

    `order_id` / `order_item_id` are a loose cross-reference back to the
    orders app — plain indexed UUIDs, not a ForeignKey. That's deliberate:
    orders' schema is still evolving, and a hard FK would force a direct
    dependency (and migration ordering) between the two apps. The orders
    app should call `inventory.services.record_consumption(...)` directly
    (same project, same process) when a sale is finalized, passing its own
    order/order-item id through so this record — and every StockLog it
    produces — can be traced back to the order that caused it.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="stock_consumption_records", on_delete=models.CASCADE
    )
    menu_item = models.ForeignKey(
        "menu.MenuItem", null=True, related_name="consumption_records", on_delete=models.SET_NULL
    )
    menu_item_name = models.CharField(max_length=150)  # snapshot
    variant = models.ForeignKey(
        "menu.MenuItemVariant", null=True, blank=True, related_name="consumption_records",
        on_delete=models.SET_NULL,
    )
    variant_name = models.CharField(max_length=100, blank=True, default="")  # snapshot
    quantity_sold = models.DecimalField(max_digits=12, decimal_places=2)
    # Loose cross-reference to the orders app — see docstring above.
    order_id = models.UUIDField(null=True, blank=True, db_index=True)
    order_item_id = models.UUIDField(null=True, blank=True, db_index=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-timestamp"]


class ConsumptionDeduction(models.Model):
    consumption = models.ForeignKey(ConsumptionRecord, related_name="deductions", on_delete=models.CASCADE)
    stock_item = models.ForeignKey(StockItem, null=True, on_delete=models.SET_NULL)
    stock_item_name = models.CharField(max_length=200)
    quantity_deducted = models.DecimalField(max_digits=12, decimal_places=2)
    unit = models.CharField(max_length=10, choices=StockUnit.choices)


class Wastage(models.Model):
    """End-of-day/shift wastage entry for a *sellable* product (e.g. 20
    Chicken Momo thrown away). Consumes ingredients via the same recipe
    used for sales, but is kept completely separate from ConsumptionRecord
    so sales reports (owned by the orders app) stay accurate — total
    theoretical consumption for a stock item is sales + wastage, computed
    on demand, never merged."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey("resturents.Restaurant", related_name="wastage_records", on_delete=models.CASCADE)
    menu_item = models.ForeignKey("menu.MenuItem", null=True, related_name="wastage", on_delete=models.SET_NULL)
    menu_item_name = models.CharField(max_length=150)  # snapshot
    variant = models.ForeignKey(
        "menu.MenuItemVariant", null=True, blank=True, related_name="wastage", on_delete=models.SET_NULL
    )
    variant_name = models.CharField(max_length=100, blank=True, default="")  # snapshot
    quantity_wasted = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=255, blank=True, default="")
    timestamp = models.DateTimeField(auto_now_add=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-timestamp"]


class WastageDeduction(models.Model):
    wastage = models.ForeignKey(Wastage, related_name="deductions", on_delete=models.CASCADE)
    stock_item = models.ForeignKey(StockItem, null=True, on_delete=models.SET_NULL)
    stock_item_name = models.CharField(max_length=200)
    quantity_deducted = models.DecimalField(max_digits=12, decimal_places=2)
    unit = models.CharField(max_length=10, choices=StockUnit.choices)


class StockLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey("resturents.Restaurant", related_name="stock_logs", on_delete=models.CASCADE)
    stock_item = models.ForeignKey(StockItem, null=True, related_name="logs", on_delete=models.SET_NULL)
    stock_item_name = models.CharField(max_length=200)
    change = models.DecimalField(max_digits=12, decimal_places=2)
    previous_qty = models.DecimalField(max_digits=12, decimal_places=2)
    new_qty = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=500)
    type = models.CharField(max_length=20, choices=LogType.choices)
    related_consumption = models.ForeignKey(ConsumptionRecord, null=True, blank=True, on_delete=models.SET_NULL)
    expiry_date = models.DateField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp"]


class StockCount(models.Model):
    """A periodic physical count (once or twice a week, not daily). Created
    as a draft snapshot of expected/system quantities; a manager fills in
    actual counted quantities, then confirming applies the variance as a
    StockAdjustment (StockLog with type=ADJUSTMENT) per item."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey("resturents.Restaurant", related_name="stock_counts", on_delete=models.CASCADE)
    status = models.CharField(max_length=10, choices=StockCountStatus.choices, default=StockCountStatus.DRAFT)
    notes = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]


class StockCountItem(models.Model):
    """One row per stock item, snapshotting the expected ("system")
    quantity at the moment the count was started. `actual_quantity` is
    filled in by the manager; left null it's simply skipped (not counted
    this round) and produces no adjustment."""

    stock_count = models.ForeignKey(StockCount, related_name="items", on_delete=models.CASCADE)
    stock_item = models.ForeignKey(StockItem, null=True, related_name="counts", on_delete=models.SET_NULL)
    stock_item_name = models.CharField(max_length=200)  # snapshot
    unit = models.CharField(max_length=10, choices=StockUnit.choices)
    system_quantity = models.DecimalField(max_digits=12, decimal_places=2)
    actual_quantity = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    reason = models.CharField(max_length=30, choices=VarianceReason.choices, blank=True, default="")
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["stock_count", "stock_item"], name="unique_stock_item_per_count")
        ]

 
class MenuItemAddonIngredient(models.Model):
    """Optional ingredient list for one menu.AddonOption (e.g. "extra
    cheese" consumes 30g of mozzarella). Not yet read by services.py — see
    module comment above."""
 
    addon = models.ForeignKey("menu.AddonOption", related_name="ingredients", on_delete=models.CASCADE)
    stock_item = models.ForeignKey(StockItem, related_name="used_in_addons", on_delete=models.PROTECT)
    quantity_required = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=10, choices=StockUnit.choices)
 
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["addon", "stock_item"], name="unique_ingredient_per_addon")
        ]