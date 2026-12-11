from datetime import date
from decimal import Decimal

from django.db.models import Sum
from rest_framework import serializers

from menu.models import Category, MenuItem, MenuItemVariant
from resturents.mixins import get_request_restaurant

from .models import (
    ConsumptionDeduction, ConsumptionRecord, MenuItemIngredient, MenuItemVariantIngredient, StockBatch,
    StockCategory, StockCount, StockCountItem, StockItem, StockLog, StockUnit, VarianceReason, Wastage,
    WastageDeduction,
)
from .unit_conversion import convert_quantity, units_compatible


def _user_restaurant(context):
    request = context.get("request")
    if request is None:
        return None
    return get_request_restaurant(request)


def expiry_status_for(earliest: date | None) -> str:
    if earliest is None:
        return "none"
    days = (earliest - date.today()).days
    if days < 0:
        return "expired"
    if days <= 3:
        return "critical"
    if days <= 7:
        return "soon"
    return "ok"


class StockCategorySerializer(serializers.ModelSerializer):
    itemCount = serializers.IntegerField(source="item_count", read_only=True, default=0)

    class Meta:
        model = StockCategory
        fields = ["id", "name", "itemCount"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Category name is required")
        restaurant = _user_restaurant(self.context)
        qs = StockCategory.objects.filter(name__iexact=value, restaurant=restaurant)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Category already exists")
        return value


class StockBatchSerializer(serializers.ModelSerializer):
    expiryDate = serializers.DateField(source="expiry_date", required=False, allow_null=True)
    arrivalDate = serializers.DateTimeField(source="arrival_date", read_only=True)
    costPerUnit = serializers.DecimalField(source="cost_per_unit", max_digits=12, decimal_places=2)

    class Meta:
        model = StockBatch
        fields = ["id", "quantity", "expiryDate", "arrivalDate", "costPerUnit"]


class StockItemSerializer(serializers.ModelSerializer):
    batches = StockBatchSerializer(many=True, read_only=True)
    categoryId = serializers.PrimaryKeyRelatedField(source="category", queryset=StockCategory.objects.all())
    categoryName = serializers.CharField(source="category.name", read_only=True)
    mediumThreshold = serializers.DecimalField(source="medium_threshold", max_digits=12, decimal_places=2)
    costPerUnit = serializers.DecimalField(source="cost_per_unit", max_digits=12, decimal_places=2)
    lastUpdated = serializers.DateTimeField(source="last_updated", read_only=True)
    quantity = serializers.SerializerMethodField()
    stockStatus = serializers.SerializerMethodField()
    expiryStatus = serializers.SerializerMethodField()
    earliestExpiry = serializers.SerializerMethodField()

    class Meta:
        model = StockItem
        fields = [
            "id", "name", "quantity", "unit", "threshold", "mediumThreshold", "costPerUnit",
            "categoryId", "categoryName", "supplier", "batches", "lastUpdated",
            "stockStatus", "expiryStatus", "earliestExpiry",
        ]

    def _quantity(self, obj):
        return getattr(obj, "computed_quantity", None) or (
            obj.batches.aggregate(t=Sum("quantity"))["t"] or Decimal("0")
        )

    def get_quantity(self, obj):
        return self._quantity(obj)

    def get_earliestExpiry(self, obj):
        return getattr(obj, "computed_earliest_expiry", None)

    def get_stockStatus(self, obj):
        qty = self._quantity(obj)
        if qty <= obj.threshold:
            return "low"
        if qty <= obj.medium_threshold:
            return "medium"
        return "ok"

    def get_expiryStatus(self, obj):
        return expiry_status_for(self.get_earliestExpiry(obj))

    def validate_categoryId(self, value):
        restaurant = _user_restaurant(self.context)
        if value.restaurant_id != getattr(restaurant, "id", None):
            raise serializers.ValidationError("Category not found")
        return value


# ─── Recipe ingredients ─────────────────────────────────────────────────────
#
# There is no standalone "Recipe" model. A recipe is a MenuItem plus its
# MenuItemIngredient rows (or, for a variant override, MenuItemVariant +
# MenuItemVariantIngredient rows) — see MenuItemRecipeSerializer below,
# which is what the Edit Recipe modal actually reads from / writes to.
#
# Each row's `quantityRequired` is expressed in its own `unit`, which can
# differ from the stock item's own storage unit as long as the two are
# dimensionally compatible (kg<->g, L<->ml, pcs<->dozen) — see
# unit_conversion.py. `stockUnit` is included read-only purely so the UI
# can show/validate against what the underlying stock item is stocked in.

class MenuItemIngredientSerializer(serializers.ModelSerializer):
    """Read view of one recipe row, nested under a menu item."""
    stockItemId = serializers.UUIDField(source="stock_item_id", read_only=True)
    stockItemName = serializers.CharField(source="stock_item.name", read_only=True)
    stockUnit = serializers.CharField(source="stock_item.unit", read_only=True)
    unit = serializers.ChoiceField(choices=StockUnit.choices, read_only=True)
    quantityRequired = serializers.DecimalField(source="quantity_required", max_digits=12, decimal_places=3)

    class Meta:
        model = MenuItemIngredient
        fields = ["id", "stockItemId", "stockItemName", "unit", "stockUnit", "quantityRequired"]


class MenuItemVariantIngredientSerializer(serializers.ModelSerializer):
    stockItemId = serializers.UUIDField(source="stock_item_id", read_only=True)
    stockItemName = serializers.CharField(source="stock_item.name", read_only=True)
    stockUnit = serializers.CharField(source="stock_item.unit", read_only=True)
    unit = serializers.ChoiceField(choices=StockUnit.choices, read_only=True)
    quantityRequired = serializers.DecimalField(source="quantity_required", max_digits=12, decimal_places=3)

    class Meta:
        model = MenuItemVariantIngredient
        fields = ["id", "stockItemId", "stockItemName", "unit", "stockUnit", "quantityRequired"]


class RecipeIngredientInputSerializer(serializers.Serializer):
    """One row of the bulk payload the Edit Recipe modal sends — the whole
    ingredient list is replaced wholesale on save (rows can be freely
    added/removed client-side before hitting Update Recipe), so this is
    intentionally a plain input serializer rather than a nested
    ModelSerializer.write.

    NOTE: this field is used both standalone (variant endpoint) and nested
    as `RecipeIngredientInputSerializer(many=True)` inside
    MenuItemRecipeUpdateSerializer. A nested field declared as a class
    attribute is only constructed once, at class-definition time — so
    restaurant-scoping can't happen in __init__ (self.context isn't set
    yet, and wouldn't be request-specific even if it were). Instead the
    queryset stays global and restaurant ownership is checked in
    validate(), where self.context correctly resolves to the current
    request on every call."""
    stockItemId = serializers.PrimaryKeyRelatedField(source="stock_item", queryset=StockItem.objects.all())
    quantityRequired = serializers.DecimalField(
        source="quantity_required", max_digits=12, decimal_places=3, min_value=Decimal("0.001")
    )
    unit = serializers.ChoiceField(choices=StockUnit.choices)

    def validate(self, data):
        stock_item, unit = data["stock_item"], data["unit"]
        restaurant = _user_restaurant(self.context)
        if stock_item.restaurant_id != getattr(restaurant, "id", None):
            raise serializers.ValidationError({"stockItemId": "Stock item not found"})
        if not units_compatible(unit, stock_item.unit):
            raise serializers.ValidationError({
                "unit": f"'{unit}' can't be used for {stock_item.name}, which is stocked in '{stock_item.unit}'."
            })
        return data


def validate_unique_ingredient_rows(rows: list[dict]) -> None:
    """Bulk-payload-level check: the same stock item can't appear twice in
    one recipe (mirrors the unique_ingredient_per_menu_item /
    unique_ingredient_per_variant DB constraints)."""
    seen = set()
    for row in rows:
        stock_item_id = row["stock_item"].id
        if stock_item_id in seen:
            raise serializers.ValidationError(
                {"ingredients": f"'{row['stock_item'].name}' is listed more than once."}
            )
        seen.add(stock_item_id)


def estimate_recipe_cost(ingredient_rows) -> Decimal:
    """Sum of (quantity, converted into the stock item's own unit) × the
    stock item's cost_per_unit — the server-side equivalent of what
    calculateCostPerRecipe() in utils.ts used to compute client-side from
    mock data."""
    total = Decimal("0")
    for ing in ingredient_rows:
        qty_in_stock_unit = convert_quantity(ing.quantity_required, ing.unit, ing.stock_item.unit)
        total += qty_in_stock_unit * ing.stock_item.cost_per_unit
    return total


class MenuItemRecipeSerializer(serializers.ModelSerializer):
    """The full 'Recipe' the Edit Recipe modal reads: menu item fields
    (name/category/selling price/description/yield) plus its ingredient
    list, with cost/margin computed live from current stock costs — same
    numbers the old client-side mock (`calculateMargin`) produced, just
    server-computed and always in sync with real stock data now."""
    categoryId = serializers.PrimaryKeyRelatedField(source="category", read_only=True)
    categoryName = serializers.CharField(source="category.name", read_only=True)
    sellingPrice = serializers.DecimalField(source="base_price", max_digits=8, decimal_places=2, read_only=True)
    imageUrl = serializers.ImageField(source="image", read_only=True, allow_null=True)
    yieldAmount = serializers.IntegerField(source="yield_amount", read_only=True)
    yieldUnit = serializers.CharField(source="yield_unit", read_only=True)
    ingredients = serializers.SerializerMethodField()
    estCost = serializers.SerializerMethodField()
    margin = serializers.SerializerMethodField()

    class Meta:
        model = MenuItem
        fields = [
            "id", "name", "categoryId", "categoryName", "sellingPrice", "description",
            "imageUrl", "yieldAmount", "yieldUnit", "ingredients", "estCost", "margin",
        ]

    def _ingredient_rows(self, obj):
        return list(obj.ingredients.select_related("stock_item"))

    def get_ingredients(self, obj):
        return MenuItemIngredientSerializer(self._ingredient_rows(obj), many=True).data

    def get_estCost(self, obj):
        return estimate_recipe_cost(self._ingredient_rows(obj))

    def get_margin(self, obj):
        cost = self.get_estCost(obj)
        if obj.base_price == 0:
            return 0
        return round(((obj.base_price - cost) / obj.base_price) * 100)


class MenuItemRecipeUpdateSerializer(serializers.Serializer):
    """Whole-screen save for the Edit Recipe modal: any of the menu-item
    level fields (all optional/partial-update) plus, if present, a
    complete replacement of the ingredient list. `save()` does both in one
    transaction so a recipe never ends up half-updated."""
    name = serializers.CharField(max_length=150, required=False)
    categoryId = serializers.PrimaryKeyRelatedField(source="category", queryset=Category.objects.all(),
                                                     required=False)
    sellingPrice = serializers.DecimalField(source="base_price", max_digits=8, decimal_places=2, required=False)
    description = serializers.CharField(required=False, allow_blank=True)
    yieldAmount = serializers.IntegerField(source="yield_amount", min_value=1, required=False)
    yieldUnit = serializers.CharField(source="yield_unit", max_length=30, required=False)
    ingredients = RecipeIngredientInputSerializer(many=True, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        restaurant = _user_restaurant(self.context)
        self.fields["categoryId"].queryset = Category.objects.filter(restaurant=restaurant)

    def validate_categoryId(self, value):
        restaurant = _user_restaurant(self.context)
        if value.restaurant_id != getattr(restaurant, "id", None):
            raise serializers.ValidationError("Category not found")
        return value

    def validate_ingredients(self, value):
        validate_unique_ingredient_rows(value)
        return value

    def save(self, **kwargs):
        from django.db import transaction as _transaction
        from .models import MenuItemIngredient as _MenuItemIngredient

        menu_item = self.instance
        with _transaction.atomic():
            for field in ("name", "category", "base_price", "description", "yield_amount", "yield_unit"):
                if field in self.validated_data:
                    setattr(menu_item, field, self.validated_data[field])
            menu_item.save()

            if "ingredients" in self.validated_data:
                menu_item.ingredients.all().delete()
                _MenuItemIngredient.objects.bulk_create([
                    _MenuItemIngredient(
                        menu_item=menu_item, stock_item=row["stock_item"],
                        quantity_required=row["quantity_required"], unit=row["unit"],
                    )
                    for row in self.validated_data["ingredients"]
                ])
        return menu_item


class MenuItemVariantIngredientsUpdateSerializer(serializers.Serializer):
    """Same idea as MenuItemRecipeUpdateSerializer's ingredient handling,
    but scoped to a single variant override. An empty list here means
    "inherit the parent MenuItem's recipe" — see _resolve_recipe() in
    services.py."""
    ingredients = RecipeIngredientInputSerializer(many=True)

    def validate_ingredients(self, value):
        validate_unique_ingredient_rows(value)
        return value

    def save(self, **kwargs):
        from django.db import transaction as _transaction
        from .models import MenuItemVariantIngredient as _MenuItemVariantIngredient

        variant = self.instance
        with _transaction.atomic():
            variant.ingredients.all().delete()
            _MenuItemVariantIngredient.objects.bulk_create([
                _MenuItemVariantIngredient(
                    variant=variant, stock_item=row["stock_item"],
                    quantity_required=row["quantity_required"], unit=row["unit"],
                )
                for row in self.validated_data["ingredients"]
            ])
        return variant


class ConsumptionDeductionSerializer(serializers.ModelSerializer):
    stockItemId = serializers.UUIDField(source="stock_item_id", read_only=True)
    stockItemName = serializers.CharField(source="stock_item_name", read_only=True)
    quantityDeducted = serializers.DecimalField(source="quantity_deducted", max_digits=12, decimal_places=2)

    class Meta:
        model = ConsumptionDeduction
        fields = ["stockItemId", "stockItemName", "quantityDeducted", "unit"]


class ConsumptionRecordSerializer(serializers.ModelSerializer):
    """Read view of an inventory consumption event. No revenue field —
    that lives in the orders app. orderId/orderItemId are whatever the
    orders app passed in when it called record_consumption(), so this
    record (and the StockLog rows it produced) can be traced back to the
    order that caused it."""
    deductions = ConsumptionDeductionSerializer(many=True, read_only=True)
    # menu_item_id / variant_id are plain integer AutoField PKs (menu.MenuItem,
    # menu.MenuItemVariant) — NOT UUIDs like the inventory models. UUIDField
    # here silently stringified them (e.g. 5 -> "5"), which broke the
    # frontend's `recipeById.get(sale.menuItemId)` lookup (number vs string
    # key) and made sales look like they had no matching recipe at all.
    menuItemId = serializers.IntegerField(source="menu_item_id", read_only=True, allow_null=True)
    menuItemName = serializers.CharField(source="menu_item_name", read_only=True)
    variantId = serializers.IntegerField(source="variant_id", read_only=True, allow_null=True)
    variantName = serializers.CharField(source="variant_name", read_only=True)
    quantitySold = serializers.DecimalField(source="quantity_sold", max_digits=12, decimal_places=2)
    orderId = serializers.UUIDField(source="order_id", read_only=True, allow_null=True)
    orderItemId = serializers.UUIDField(source="order_item_id", read_only=True, allow_null=True)

    class Meta:
        model = ConsumptionRecord
        fields = ["id", "menuItemId", "menuItemName", "variantId", "variantName",
                  "quantitySold", "orderId", "orderItemId", "deductions", "timestamp"]


class ConsumptionCreateSerializer(serializers.Serializer):
    """Input for POST /api/stock-consumption/. orderId/orderItemId are
    optional plain UUIDs (no FK/queryset — see ConsumptionRecord's
    docstring in models.py) so a caller outside this process — or the
    orders app before it exists as a Django app here — can still tag a
    consumption event with the order that triggered it."""
    menuItemId = serializers.PrimaryKeyRelatedField(source="menu_item", queryset=MenuItem.objects.all())
    variantId = serializers.PrimaryKeyRelatedField(
        source="variant", queryset=MenuItemVariant.objects.all(), required=False, allow_null=True
    )
    quantitySold = serializers.DecimalField(source="quantity_sold", max_digits=12, decimal_places=2,
                                             min_value=Decimal("0.01"))
    orderId = serializers.UUIDField(source="order_id", required=False, allow_null=True)
    orderItemId = serializers.UUIDField(source="order_item_id", required=False, allow_null=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        restaurant = _user_restaurant(self.context)
        self.fields["menuItemId"].queryset = MenuItem.objects.filter(restaurant=restaurant)
        self.fields["variantId"].queryset = MenuItemVariant.objects.filter(menu_item__restaurant=restaurant)

    def validate(self, data):
        variant, menu_item = data.get("variant"), data["menu_item"]
        if variant and variant.menu_item_id != menu_item.id:
            raise serializers.ValidationError({"variantId": "Variant does not belong to this menu item."})
        return data


class WastageDeductionSerializer(serializers.ModelSerializer):
    stockItemId = serializers.UUIDField(source="stock_item_id", read_only=True)
    stockItemName = serializers.CharField(source="stock_item_name", read_only=True)
    quantityDeducted = serializers.DecimalField(source="quantity_deducted", max_digits=12, decimal_places=2)

    class Meta:
        model = WastageDeduction
        fields = ["stockItemId", "stockItemName", "quantityDeducted", "unit"]


class WastageRecordSerializer(serializers.ModelSerializer):
    deductions = WastageDeductionSerializer(many=True, read_only=True)
    # Same fix as ConsumptionRecordSerializer above — these are integer
    # menu.MenuItem / menu.MenuItemVariant PKs, not UUIDs.
    menuItemId = serializers.IntegerField(source="menu_item_id", read_only=True, allow_null=True)
    menuItemName = serializers.CharField(source="menu_item_name", read_only=True)
    variantId = serializers.IntegerField(source="variant_id", read_only=True, allow_null=True)
    variantName = serializers.CharField(source="variant_name", read_only=True)
    quantityWasted = serializers.DecimalField(source="quantity_wasted", max_digits=12, decimal_places=2)

    class Meta:
        model = Wastage
        fields = ["id", "menuItemId", "menuItemName", "variantId", "variantName",
                  "quantityWasted", "reason", "deductions", "timestamp"]


class WastageCreateSerializer(serializers.Serializer):
    """Same shape as ConsumptionCreateSerializer — a wastage entry is 'how
    many of this product were thrown away', consuming the same recipe as a
    sale would, but recorded on the separate Wastage model so it never
    affects quantity_sold / anything the orders app owns."""
    menuItemId = serializers.PrimaryKeyRelatedField(source="menu_item", queryset=MenuItem.objects.all())
    variantId = serializers.PrimaryKeyRelatedField(
        source="variant", queryset=MenuItemVariant.objects.all(), required=False, allow_null=True
    )
    quantityWasted = serializers.DecimalField(source="quantity_wasted", max_digits=12, decimal_places=2,
                                               min_value=Decimal("0.01"))
    reason = serializers.CharField(required=False, allow_blank=True, default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        restaurant = _user_restaurant(self.context)
        self.fields["menuItemId"].queryset = MenuItem.objects.filter(restaurant=restaurant)
        self.fields["variantId"].queryset = MenuItemVariant.objects.filter(menu_item__restaurant=restaurant)

    def validate(self, data):
        variant, menu_item = data.get("variant"), data["menu_item"]
        if variant and variant.menu_item_id != menu_item.id:
            raise serializers.ValidationError({"variantId": "Variant does not belong to this menu item."})
        return data


class StockLogSerializer(serializers.ModelSerializer):
    stockItemId = serializers.UUIDField(source="stock_item_id", read_only=True)
    stockItemName = serializers.CharField(source="stock_item_name", read_only=True)
    previousQty = serializers.DecimalField(source="previous_qty", max_digits=12, decimal_places=2)
    newQty = serializers.DecimalField(source="new_qty", max_digits=12, decimal_places=2)
    relatedConsumptionId = serializers.UUIDField(source="related_consumption_id", read_only=True)
    expiryDate = serializers.DateField(source="expiry_date", read_only=True)

    class Meta:
        model = StockLog
        fields = ["id", "stockItemId", "stockItemName", "change", "previousQty", "newQty",
                  "reason", "type", "relatedConsumptionId", "expiryDate", "timestamp"]


class StockCorrectionSerializer(serializers.Serializer):
    """Input for POST /stock-items/{id}/correct-stock/ — the admin directly
    states what the system stock should be; services.correct_stock() logs
    the difference as an ADJUSTMENT. No physical-count/variance workflow
    here (see StockCount for that) — this is the "just fix the number"
    path."""
    newQuantity = serializers.DecimalField(source="new_quantity", max_digits=12, decimal_places=2,
                                            min_value=Decimal("0"))
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class DailyStockSummarySerializer(serializers.Serializer):
    """One day's row in an item's stock ledger — see
    services.daily_stock_history(). Everything here is derived from
    StockLog on read, not stored, so `movements` doubles as the audit
    trail behind openingStock/closingStock for that day (and shows exactly
    which day any restock landed on)."""
    date = serializers.DateField()
    openingStock = serializers.DecimalField(source="opening_stock", max_digits=12, decimal_places=2)
    added = serializers.DecimalField(max_digits=12, decimal_places=2)
    used = serializers.DecimalField(max_digits=12, decimal_places=2)
    waste = serializers.DecimalField(max_digits=12, decimal_places=2)
    adjustment = serializers.DecimalField(max_digits=12, decimal_places=2)
    closingStock = serializers.DecimalField(source="closing_stock", max_digits=12, decimal_places=2)
    movements = StockLogSerializer(many=True)


class StockCountItemSerializer(serializers.ModelSerializer):
    """Read view of one row in a stock count — system quantity is the
    snapshot taken when the count was started; variance is derived, not
    stored, so it always reflects whatever actualQuantity currently holds."""
    stockItemId = serializers.UUIDField(source="stock_item_id", read_only=True)
    stockItemName = serializers.CharField(source="stock_item_name", read_only=True)
    systemQuantity = serializers.DecimalField(source="system_quantity", max_digits=12, decimal_places=2,
                                               read_only=True)
    actualQuantity = serializers.DecimalField(source="actual_quantity", max_digits=12, decimal_places=2,
                                               read_only=True, allow_null=True)
    variance = serializers.SerializerMethodField()

    class Meta:
        model = StockCountItem
        fields = ["stockItemId", "stockItemName", "unit", "systemQuantity", "actualQuantity",
                  "variance", "reason", "note"]

    def get_variance(self, obj):
        if obj.actual_quantity is None:
            return None
        return obj.actual_quantity - obj.system_quantity


class StockCountSerializer(serializers.ModelSerializer):
    items = StockCountItemSerializer(many=True, read_only=True)
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)
    confirmedAt = serializers.DateTimeField(source="confirmed_at", read_only=True)

    class Meta:
        model = StockCount
        fields = ["id", "status", "notes", "items", "createdAt", "confirmedAt"]


class StockCountEntrySerializer(serializers.Serializer):
    """One row of the bulk payload a manager submits while filling in a
    draft stock count: PATCH /stock-counts/{id}/counts/ with a list of
    these. Only items included here get an actualQuantity; anything left
    out stays uncounted and produces no adjustment on confirm."""
    stockItemId = serializers.PrimaryKeyRelatedField(source="stock_item", queryset=StockItem.objects.all())
    actualQuantity = serializers.DecimalField(source="actual_quantity", max_digits=12, decimal_places=2,
                                               min_value=Decimal("0"))
    reason = serializers.ChoiceField(choices=VarianceReason.choices, required=False, allow_blank=True, default="")
    note = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_stockItemId(self, value):
        restaurant = _user_restaurant(self.context)
        if value.restaurant_id != getattr(restaurant, "id", None):
            raise serializers.ValidationError("Stock item not found")
        return value