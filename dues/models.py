"""Due ledgers for the Customer Due and Supplier Due dashboards.

Both sides work the same way: a party (customer / supplier) owns a list of
ledger entries, and the party's outstanding balance is *calculated* from
those entries, never stored — so it can't drift out of sync:

    balance = sum(entry.bill_amount) - sum(entry.paid)

  * "Add due"   -> an entry with bill_amount > 0 (and optionally paid > 0 if
                   part of it was settled on the spot)
  * "Pay due"   -> an entry with bill_amount = 0 and paid > 0
  * entry.due   -> bill_amount - paid (negative for a payment), exactly the
                   `due` the dashboard's Transaction type expects.

Customers are billing.Customer (the same rows BillingModal's "Add Customer"
popup creates). A bill settled with an unpaid balance writes its own
CustomerDueEntry — see services.record_bill_due, called from
billing.services.settle_with_bill.
"""

import uuid
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


def _money_field():
    return models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )


class PaymentType(models.TextChoices):
    CASH = "cash", "Cash"
    ONLINE = "online", "Online"


class DueEntryBase(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    date = models.DateField(default=timezone.localdate)
    bill_amount = _money_field()  # amount added to what's owed
    paid = _money_field()  # amount paid off
    remarks = models.CharField(max_length=255, blank=True, default="")
    # How a payment was made (Pay Due popup). Blank on entries that aren't a
    # payment (added dues, bill dues) and on payments recorded before these
    # fields existed. `payment_provider` is the bank / wallet *name* copied
    # from resturents.BankQrCode when payment_type is online — a snapshot,
    # same idea as billing.Bill.digital_provider, so renaming or deleting a
    # BankQrCode later never rewrites history.
    payment_type = models.CharField(max_length=10, choices=PaymentType.choices, blank=True, default="")
    payment_provider = models.CharField(max_length=100, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        # date first, created_at as tie-break: running totals in the
        # transaction history depend on this being stable.
        ordering = ["date", "created_at"]

    @property
    def due(self) -> Decimal:
        return self.bill_amount - self.paid


class Supplier(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant", related_name="due_suppliers", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30)
    address = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["restaurant", "phone"], name="unique_supplier_phone_per_restaurant")
        ]

    def __str__(self):
        return self.name


class SupplierDueEntry(DueEntryBase):
    supplier = models.ForeignKey(Supplier, related_name="due_entries", on_delete=models.CASCADE)

    def __str__(self):
        return f"{self.supplier} {self.date} +{self.bill_amount} -{self.paid}"


class CustomerDueEntry(DueEntryBase):
    customer = models.ForeignKey("billing.Customer", related_name="due_entries", on_delete=models.CASCADE)
    # Set only for dues that came from settling a bill at the POS. OneToOne
    # makes record_bill_due idempotent (one bill -> at most one entry).
    bill = models.OneToOneField(
        "billing.Bill", null=True, blank=True, related_name="due_entry", on_delete=models.SET_NULL
    )

    def __str__(self):
        return f"{self.customer} {self.date} +{self.bill_amount} -{self.paid}"