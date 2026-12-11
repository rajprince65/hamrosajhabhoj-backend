from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

# Adjust this import to match wherever your Restaurant model actually lives
# (it's the same tenant model used by BankQrCode / DeliveryCharge).
from resturents.models import Restaurant


class ExpenseCategory(models.Model):
    """A spending bucket scoped to one restaurant, e.g. 'Raw Material',
    'Salary', 'Utilities'. Each restaurant manages its own category list
    from the Add Category screen -- categories never leak across tenants."""

    restaurant = models.ForeignKey(
        Restaurant, related_name="expense_categories", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "name"], name="unique_expense_category_per_restaurant"
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.restaurant.name})"


class Expense(models.Model):
    """A single expense entry logged against a restaurant."""

    class PaymentMethod(models.TextChoices):
        CASH = "Cash", "Cash"
        CARD = "Card", "Card"
        CHECK = "Check", "Check"
        ONLINE = "Online", "Online"

    restaurant = models.ForeignKey(
        Restaurant, related_name="expenses", on_delete=models.CASCADE
    )
    category = models.ForeignKey(
        ExpenseCategory,
        related_name="expenses",
        on_delete=models.PROTECT,
        help_text="PROTECT so a category can't be deleted out from under existing expenses.",
    )
    title = models.CharField(max_length=200)
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    date = models.DateField()
    vendor = models.CharField(max_length=150, blank=True)
    # Free text on purpose: besides Cash/Card/Check/Online this holds the
    # restaurant's own bank / wallet names (BankQrCode.bank_name, up to 100
    # chars), so no `choices` (they would make the API reject e.g. "eSewa").
    payment_method = models.CharField(max_length=100, default=PaymentMethod.CASH)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="expenses_logged",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-created_at"]
        indexes = [
            models.Index(fields=["restaurant", "date"]),
            models.Index(fields=["restaurant", "category"]),
        ]

    def __str__(self):
        return f"{self.title} - {self.amount} ({self.restaurant.name})"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.category_id and self.category.restaurant_id != self.restaurant_id:
            raise ValidationError("Category must belong to the same restaurant as the expense.")