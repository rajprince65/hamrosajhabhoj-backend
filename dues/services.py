"""Ledger maths and the only code that writes ledger entries."""

from datetime import date as date_type
from decimal import Decimal

from django.db import transaction
from django.db.models import DecimalField, F, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import CustomerDueEntry, PaymentType

_MONEY = DecimalField(max_digits=14, decimal_places=2)
_ZERO = Value(Decimal("0.00"), output_field=_MONEY)


class DueError(Exception):
    """Rendered by the views as {"detail": message, "code": code}, the same
    contract billing.views uses for BillingError."""

    def __init__(self, message: str, *, code: str = "due_error", status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def with_balance(queryset):
    """Annotate each party with `total_due` (billed - paid) in one query."""
    return queryset.annotate(
        billed_total=Coalesce(Sum("due_entries__bill_amount"), _ZERO, output_field=_MONEY),
        paid_total=Coalesce(Sum("due_entries__paid"), _ZERO, output_field=_MONEY),
    ).annotate(total_due=F("billed_total") - F("paid_total"))


def balance_of(party) -> Decimal:
    totals = party.due_entries.aggregate(
        billed=Coalesce(Sum("bill_amount"), _ZERO, output_field=_MONEY),
        paid=Coalesce(Sum("paid"), _ZERO, output_field=_MONEY),
    )
    return totals["billed"] - totals["paid"]


def _lock(party):
    # Row lock on the party so two simultaneous payments can't both pass the
    # "not more than the balance" check.
    return type(party).objects.select_for_update().get(pk=party.pk)


@transaction.atomic
def add_due(party, *, bill_amount: Decimal, paid: Decimal, date: date_type, remarks: str):
    party = _lock(party)
    return party.due_entries.create(bill_amount=bill_amount, paid=paid, date=date, remarks=remarks)


@transaction.atomic
def pay_due(
    party,
    *,
    amount: Decimal,
    date: date_type,
    remarks: str,
    payment_type: str = PaymentType.CASH,
    payment_provider: str = "",
):
    party = _lock(party)
    balance = balance_of(party)
    if amount > balance:
        raise DueError(
            f"Payment of Rs. {amount:.2f} is more than the outstanding Rs. {balance:.2f}.",
            code="payment_exceeds_due",
        )
    return party.due_entries.create(
        bill_amount=Decimal("0.00"),
        paid=amount,
        date=date,
        remarks=remarks,
        payment_type=payment_type,
        # Only online payments carry a bank / wallet name.
        payment_provider=payment_provider if payment_type == PaymentType.ONLINE else "",
    )


def record_bill_due(bill, *, entry_date: date_type | None = None):
    """Called by billing.services.settle_with_bill inside its transaction:
    a bill settled with an unpaid balance becomes a due against its customer.
    Idempotent (keyed on the bill), so the backfill command can reuse it."""
    if bill.customer_id is None or bill.due_amount <= 0:
        return None
    entry, _ = CustomerDueEntry.objects.update_or_create(
        bill=bill,
        defaults={
            "customer_id": bill.customer_id,
            "bill_amount": bill.due_amount,
            "paid": Decimal("0.00"),
            "date": entry_date or timezone.localdate(),
            "remarks": f"Bill #{bill.bill_no} (Order #{bill.order_no})",
        },
    )
    return entry