"""One-call dues summary for the main dashboard's stat cards.

    GET /api/dues/summary/?date=YYYY-MM-DD      (date defaults to today)

For each side (customer / supplier) it returns, for the selected day:

  outstanding       balance owed as of the END of that day
                    (sum of bill_amount - sum of paid, for entries dated <= day)
  addedOnDay        new dues recorded on that day
  paidOnDay         everything paid on that day
  paymentCount      how many entries on that day had paid > 0
  paidCash/Online   split of paidOnDay by payment_type (+ counts)
  paidUnspecified   paid on that day with no payment_type recorded
                    (older payments, or the part paid on the spot in "Add due")

Same ledger maths as services.balance_of, just aggregated for a whole
restaurant in two queries instead of one request per party.
"""

from datetime import date as date_type
from decimal import Decimal

from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user

from .models import CustomerDueEntry, PaymentType, SupplierDueEntry

_MONEY = DecimalField(max_digits=14, decimal_places=2)
_ZERO = Value(Decimal("0.00"), output_field=_MONEY)


def _sum(field: str, **kwargs):
    return Coalesce(Sum(field, **kwargs), _ZERO, output_field=_MONEY)


def summarise(entries, day: date_type) -> dict:
    """`entries` must already be scoped to one restaurant."""
    # NOTE: aggregate aliases must not share a name with a model field
    # (`paid`, `bill_amount`, ...) — otherwise Q(paid__gt=0) below resolves to
    # the aggregate instead of the column and Django raises
    # "Cannot compute Count('paid'): 'paid' is an aggregate". Hence the t_ prefix.
    up_to_day = entries.filter(date__lte=day).aggregate(
        t_billed=_sum("bill_amount"),
        t_paid=_sum("paid"),
    )

    cash = Q(payment_type=PaymentType.CASH)
    online = Q(payment_type=PaymentType.ONLINE)
    paid_something = Q(paid__gt=0)
    on_day = entries.filter(date=day).aggregate(
        t_added=_sum("bill_amount"),
        t_paid=_sum("paid"),
        t_payments=Count("id", filter=paid_something),
        t_cash=_sum("paid", filter=cash),
        t_cash_n=Count("id", filter=paid_something & cash),
        t_online=_sum("paid", filter=online),
        t_online_n=Count("id", filter=paid_something & online),
    )

    unspecified = on_day["t_paid"] - on_day["t_cash"] - on_day["t_online"]
    return {
        "outstanding": float(up_to_day["t_billed"] - up_to_day["t_paid"]),
        "addedOnDay": float(on_day["t_added"]),
        "paidOnDay": float(on_day["t_paid"]),
        "paymentCount": on_day["t_payments"],
        "paidCash": float(on_day["t_cash"]),
        "paidCashCount": on_day["t_cash_n"],
        "paidOnline": float(on_day["t_online"]),
        "paidOnlineCount": on_day["t_online_n"],
        "paidUnspecified": float(unspecified),
    }


class DueSummaryView(APIView):
    permission_classes = [IsAuthenticated, HasRestaurantPermission("dues.view")]

    def get(self, request):
        raw = request.query_params.get("date")
        if raw:
            try:
                day = date_type.fromisoformat(raw)
            except ValueError:
                raise ValidationError({"date": "Use the format YYYY-MM-DD."})
        else:
            day = timezone.localdate()

        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        if restaurant is None:
            return Response(
                {"detail": "No restaurant is linked to this account.", "code": "no_restaurant"},
                status=403,
            )

        return Response(
            {
                "date": day.isoformat(),
                "customer": summarise(CustomerDueEntry.objects.filter(customer__restaurant=restaurant), day),
                "supplier": summarise(SupplierDueEntry.objects.filter(supplier__restaurant=restaurant), day),
            }
        )