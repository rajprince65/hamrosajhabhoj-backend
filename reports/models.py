"""Reports app storage.

Almost everything the Reports page shows is *derived* from existing tables
(billing.Bill / BillLine, orders.Order, table_management.Table), so this app
only owns the two things that have no home elsewhere:

- MonthlyRevenueTarget  -> the "Monthly Revenue Target" card
- CustomerFeedback      -> the "Customer Satisfaction" radar + staff rating
"""
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


def _rating():
    return models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])


class MonthlyRevenueTarget(models.Model):
    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="revenue_targets", on_delete=models.CASCADE
    )
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(12)])
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-year", "-month"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "year", "month"], name="unique_revenue_target_per_month"
            )
        ]

    def __str__(self):
        return f"{self.restaurant} {self.year}-{self.month:02d}: {self.amount}"


class CustomerFeedback(models.Model):
    """One customer's 1-5 ratings, optionally tied to the order they're about.
    The order link is what lets Staff Performance show an average rating per
    waiter (Order.taken_by)."""

    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="customer_feedback", on_delete=models.CASCADE
    )
    order = models.OneToOneField(
        "orders.Order", null=True, blank=True, related_name="feedback", on_delete=models.SET_NULL
    )
    food_quality = _rating()
    service = _rating()
    ambience = _rating()
    value_for_money = _rating()
    cleanliness = _rating()
    comment = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["restaurant", "created_at"])]

    def __str__(self):
        return f"Feedback {self.pk} ({self.restaurant})"