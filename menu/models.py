from django.core.exceptions import ValidationError
from django.db import models


class Category(models.Model):
    """Corresponds to `Category` used in CategoryManager.tsx / MenuManager.tsx.
    Note: `itemCount` is NOT stored here — it's derived (Count of related
    menu items) and annotated onto the queryset in the view instead.
    """

    # This is a multi-restaurant SaaS: every restaurant's data is fully
    # isolated from every other restaurant's (request.user.restaurant).
    # There is NO "branch" concept - one restaurant = one location = one menu.
    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="menu_categories", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name_plural = "categories"
        # A category name only needs to be unique within a restaurant —
        # two different restaurants can both have "Desserts".
        constraints = [
            models.UniqueConstraint(
                "restaurant", models.functions.Lower("name"), name="unique_category_name_per_restaurant"
            )
        ]

    def __str__(self):
        return self.name

    def clean(self):
        qs = Category.objects.filter(name__iexact=self.name, restaurant=self.restaurant)
        if self.pk:
            qs = qs.exclude(pk=self.pk)
        if qs.exists():
            raise ValidationError({"name": "Category already exists"})


class MenuItem(models.Model):
    """Also doubles as the "Recipe" the frontend's Edit Recipe modal edits.
    There is deliberately no standalone Recipe model: recipeName/category/
    sellingPrice/description/yield are just MenuItem fields, and the
    ingredient list is `inventory.MenuItemIngredient` rows related to this
    item (see inventory/serializers.py:MenuItemRecipeSerializer, which is
    what actually assembles the "recipe" the modal reads/writes)."""

    STATUS_CHOICES = [("active", "Active"), ("inactive", "Inactive")]

    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="menu_items", on_delete=models.CASCADE
    )
    category = models.ForeignKey(Category, related_name="menu_items", on_delete=models.PROTECT)
    name = models.CharField(max_length=150)
    base_price = models.DecimalField(max_digits=8, decimal_places=2)
    # Cost of the takeaway/delivery packaging (box, bag, container) for one
    # unit of this item. Charged on top of unit_price ONLY when an order
    # line's order_type is takeaway or delivery — dine-in never packs food,
    # so it's simply never applied there. See orders.services.
    # _create_order_item, which is where this gets snapshotted onto
    # OrderItem.packaging_cost at order time.
    packaging_cost = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    short_code = models.CharField(max_length=30, blank=True)
    image = models.ImageField(upload_to="menu_items/", null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="active")
    # No branches -> no "2 of 3 branches" badge, no per-location override.
    # This is just a plain on/off toggle set directly on the item.
    is_available = models.BooleanField(default=True)
    seasonal = models.BooleanField(default=False)

    # ── Recipe-card fields (Edit Recipe modal) ──
    description = models.TextField(blank=True, default="")
    # "This recipe yields 1 plate" — how many sellable units one pass of the
    # recipe produces, and in what unit. yield_unit is deliberately a free
    # CharField (not a choices field): the frontend's YieldUnit type allows
    # arbitrary custom strings alongside the common ones (piece, plate,
    # bowl, ...), so we don't want the backend rejecting a value the UI
    # itself is happy to accept.
    yield_amount = models.PositiveIntegerField(default=1)
    yield_unit = models.CharField(max_length=30, default="plate")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class MenuItemVariant(models.Model):
    menu_item = models.ForeignKey(MenuItem, related_name="variants", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    # Optional override of the parent item's packaging_cost — e.g. a
    # "Large" variant might need a bigger, pricier box than what the item's
    # own packaging_cost assumes. When an order line picks this variant,
    # orders.services._create_order_item uses THIS value instead of the
    # parent MenuItem's packaging_cost, but ONLY when it's actually set
    # (> 0) — a variant left at the 0 default simply inherits the parent
    # item's packaging_cost, so restaurants that don't need per-variant
    # packaging pricing can ignore this field entirely. Only applied on
    # takeaway/delivery lines, same as the item-level field (see that
    # function's docstring).
    packaging_cost = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    image = models.ImageField(upload_to="menu_item_variants/", null=True, blank=True)
    is_available = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["sort_order"]

    def __str__(self):
        return f"{self.menu_item.name} — {self.name}"


class AddonOption(models.Model):
    """An optional, per-item extra charge — "extra cheese +Rs50" — added
    to an OrderFood.tsx cart line on top of the item's base price/variant.
    Deliberately modeled the same way as MenuItemVariant (its own table,
    own price, own availability/sort_order) rather than as free-text JSON
    on the order line, specifically so it CAN eventually gain its own
    ingredient list — see inventory's MenuItemAddonIngredient, added
    alongside this — the same way MenuItemVariant already can via
    MenuItemVariantIngredient. Not wired into stock deduction yet: orders.
    services.create_order() snapshots name/price onto OrderItemAddon but
    inventory.services.record_consumption() doesn't resolve addon
    ingredients yet — only the base item/variant recipe."""

    menu_item = models.ForeignKey(MenuItem, related_name="addons", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    is_available = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["sort_order"]

    def __str__(self):
        return f"{self.menu_item.name} — {self.name}"