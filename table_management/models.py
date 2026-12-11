from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models


class Floor(models.Model):
    """Corresponds to `Floor` in FloorManager.tsx."""

    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="floors", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                "restaurant", models.functions.Lower("name"), name="unique_floor_name_per_restaurant"
            )
        ]

    def __str__(self):
        return self.name

    def clean(self):
        # Mirrors: floors.some(f => f.name.toLowerCase() === name.toLowerCase())
        qs = Floor.objects.filter(name__iexact=self.name, restaurant=self.restaurant)
        if self.pk:
            qs = qs.exclude(pk=self.pk)
        if qs.exists():
            raise ValidationError({"name": "Floor already exists"})


class Table(models.Model):
    """Corresponds to `Table` in FloorManager.tsx. No restaurant FK of its
    own — it's scoped through its floor (floor.restaurant)."""

    floor = models.ForeignKey(Floor, related_name="tables", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    # Rate charged PER HOUR while a dine-in order sits on this table — e.g. a
    # private cabin / pool table / VIP room. 0 (the default) means an
    # ordinary table with no time charge. The charge itself is calculated in
    # half-hour blocks, rounded down (see table_management.charging), when the
    # order is billed.
    #
    # This value is only ever a *current* setting for the table. An order
    # snapshots it when it's placed on the table (or shifted onto it — see
    # orders.Order.table_hourly_rate), and the bill freezes the resulting
    # amount (billing.Bill.table_charge_amount), so changing the rate later
    # never rewrites an already-placed order or already-settled bill.
    hourly_charge = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.floor.name} / {self.name}"

    def clean(self):
        qs = Table.objects.filter(floor=self.floor, name__iexact=self.name)
        if self.pk:
            qs = qs.exclude(pk=self.pk)
        if qs.exists():
            raise ValidationError({"name": "A table with this name already exists on this floor."})