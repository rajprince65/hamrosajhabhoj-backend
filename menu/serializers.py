from decimal import Decimal, InvalidOperation

from rest_framework import serializers

from inventory.models import StockItem
from inventory.serializers import MenuItemIngredientSerializer, MenuItemVariantIngredientSerializer
from resturents.mixins import get_request_restaurant

from .models import Category, MenuItem, MenuItemVariant


def _user_restaurant(context):
    """Resolve the restaurant exactly the way TenantScopedQuerysetMixin does."""
    request = context.get("request")
    return get_request_restaurant(request) if request else None


class CategorySerializer(serializers.ModelSerializer):
    itemCount = serializers.IntegerField(source="item_count", read_only=True, default=0)

    class Meta:
        model = Category
        fields = ["id", "name", "itemCount"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Category name is required")
        restaurant = _user_restaurant(self.context)
        qs = Category.objects.filter(name__iexact=value, restaurant=restaurant)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Category already exists")
        return value


class VariantSerializer(serializers.ModelSerializer):
    isAvailable = serializers.BooleanField(source="is_available")
    sortOrder = serializers.IntegerField(source="sort_order")
    # 0 (the default) means "inherit the parent item's packaging cost" —
    # see MenuItemVariant.packaging_cost's docstring and
    # orders.services._create_order_item for where that fallback happens.
    packagingCost = serializers.DecimalField(source="packaging_cost", max_digits=8, decimal_places=2)
    ingredients = MenuItemVariantIngredientSerializer(many=True, read_only=True)

    class Meta:
        model = MenuItemVariant
        fields = ["id", "name", "price", "packagingCost", "image", "isAvailable", "sortOrder", "ingredients"]


class MenuItemSerializer(serializers.ModelSerializer):
    categoryId = serializers.PrimaryKeyRelatedField(source="category", queryset=Category.objects.all())
    basePrice = serializers.DecimalField(source="base_price", max_digits=8, decimal_places=2)
    # Per-unit cost of takeaway/delivery packaging for this item. Only ever
    # actually charged on an order when that order line is takeaway or
    # delivery — see orders.services._create_order_item.
    packagingCost = serializers.DecimalField(source="packaging_cost", max_digits=8, decimal_places=2)
    shortCode = serializers.CharField(source="short_code", required=False, allow_blank=True)
    # No branches -> availability is a plain, directly-settable field now
    # (previously computed from per-branch pricing rows, so it used to be
    # read-only here).
    isAvailable = serializers.BooleanField(source="is_available")
    variants = VariantSerializer(many=True, read_only=True)
    ingredients = MenuItemIngredientSerializer(many=True, read_only=True)
    costPerServing = serializers.SerializerMethodField()
    marginPercent = serializers.SerializerMethodField()

    class Meta:
        model = MenuItem
        fields = [
            "id", "name", "categoryId", "basePrice", "packagingCost", "shortCode",
            "image", "status", "isAvailable", "seasonal", "variants", "ingredients",
            "costPerServing", "marginPercent",
        ]

    def get_costPerServing(self, obj):
        return sum(
            (ingredient.stock_item.cost_per_unit * ingredient.quantity_required
             for ingredient in obj.ingredients.all()),
            Decimal("0"),
        )

    def get_marginPercent(self, obj):
        cost = self.get_costPerServing(obj)
        if obj.base_price == 0:
            return 0
        return round(((obj.base_price - cost) / obj.base_price) * 100)


class MenuItemIngredientInputSerializer(serializers.Serializer):
    stockItemId = serializers.CharField()
    quantityRequired = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal("0.001"))

    def validate_stockItemId(self, value):
        restaurant = _user_restaurant(self.context)
        if not StockItem.objects.filter(pk=value, restaurant=restaurant).exists():
            raise serializers.ValidationError("Stock item not found")
        return value


class MenuItemVariantInputSerializer(serializers.Serializer):
    id = serializers.CharField(required=False, allow_blank=True)
    name = serializers.CharField(required=False, allow_blank=True, default="")
    price = serializers.CharField(required=False, allow_blank=True, default="0")
    # Optional per-variant override of the parent item's packaging cost —
    # see MenuItemVariant.packaging_cost's docstring. "0"/blank means "no
    # override, inherit the item's packaging cost".
    packagingCost = serializers.CharField(required=False, allow_blank=True, default="0")
    isAvailable = serializers.BooleanField(required=False, default=True)
    sortOrder = serializers.IntegerField(required=False, default=1)
    image_key = serializers.CharField(required=False, allow_blank=True)
    ingredients = MenuItemIngredientInputSerializer(many=True, required=False, default=list)

    def validate_price(self, value):
        if value in (None, ""):
            return Decimal("0")
        try:
            return Decimal(str(value))
        except InvalidOperation:
            raise serializers.ValidationError("Valid price required")

    def validate_packagingCost(self, value):
        if value in (None, ""):
            return Decimal("0")
        try:
            value = Decimal(str(value))
        except InvalidOperation:
            raise serializers.ValidationError("Valid packaging cost required")
        if value < 0:
            raise serializers.ValidationError("Valid packaging cost required")
        return value


class MenuItemInputSerializer(serializers.Serializer):
    name = serializers.CharField(error_messages={"required": "Name required", "blank": "Name required"})
    categoryId = serializers.IntegerField(
        error_messages={"required": "Category required", "invalid": "Category required"}
    )
    basePrice = serializers.CharField(
        error_messages={"required": "Valid price required", "blank": "Valid price required"}
    )
    # Optional — defaults to 0 so existing callers/items that don't send it
    # aren't affected.
    packagingCost = serializers.CharField(required=False, allow_blank=True, default="0")
    shortCode = serializers.CharField(required=False, allow_blank=True, default="")
    status = serializers.ChoiceField(choices=["active", "inactive"], default="active")
    isAvailable = serializers.BooleanField(required=False, default=True)
    seasonal = serializers.BooleanField(default=False)
    image_key = serializers.CharField(required=False, allow_blank=True)
    variants = MenuItemVariantInputSerializer(many=True, required=False, default=list)
    ingredients = MenuItemIngredientInputSerializer(many=True, required=False, default=list)

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name required")
        return value

    def validate_basePrice(self, value):
        try:
            value = Decimal(str(value))
        except (TypeError, ValueError, InvalidOperation):
            raise serializers.ValidationError("Valid price required")
        if value < 0:
            raise serializers.ValidationError("Valid price required")
        return value

    def validate_packagingCost(self, value):
        if value in (None, ""):
            return Decimal("0")
        try:
            value = Decimal(str(value))
        except (TypeError, ValueError, InvalidOperation):
            raise serializers.ValidationError("Valid packaging cost required")
        if value < 0:
            raise serializers.ValidationError("Valid packaging cost required")
        return value

    def validate_categoryId(self, value):
        restaurant = _user_restaurant(self.context)
        if not Category.objects.filter(pk=value, restaurant=restaurant).exists():
            raise serializers.ValidationError("Category required")
        return value