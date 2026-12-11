from datetime import date, timedelta

from django.db.models.deletion import ProtectedError
from django.db.models import Count, Q, Sum
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from .models import Expense, ExpenseCategory
from .permissions import BelongsToRestaurant
from .serializers import ExpenseCategorySerializer, ExpenseSerializer
from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user


class ExpensePagination(PageNumberPagination):
    page_size = 5
    page_size_query_param = "page_size"
    max_page_size = 100


def _period_range(period: str):
    """Maps the frontend's TimeFilter values to a (start, end) date range."""
    today = date.today()
    if period == "today":
        return today, today
    if period == "weekly":
        return today - timedelta(days=7), today
    if period == "monthly":
        return today.replace(day=1), today
    return None, None


class ExpenseCategoryViewSet(viewsets.ModelViewSet):
    serializer_class = ExpenseCategorySerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [permissions.IsAuthenticated(), BelongsToRestaurant(), HasRestaurantPermission("expenses.view")()]
        if self.action == "create":
            return [permissions.IsAuthenticated(), BelongsToRestaurant(), HasRestaurantPermission("expenses.create")()]
        if self.action in ("update", "partial_update", "destroy"):
            return [permissions.IsAuthenticated(), BelongsToRestaurant(), HasRestaurantPermission("expenses.update")()]
        return [permissions.IsAuthenticated(), BelongsToRestaurant()]

    def get_queryset(self):
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)
        return ExpenseCategory.objects.filter(restaurant=restaurant)

    def perform_create(self, serializer):
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)
        serializer.save(restaurant=restaurant)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError as exc:
            raise ValidationError(
                {
                    "detail": (
                        f'Cannot delete "{instance.name}" because it is used by '
                        "existing expenses. Delete or reassign those expenses first."
                    )
                }
            ) from exc


class ExpenseViewSet(viewsets.ModelViewSet):
    """
    Query params (all optional, all combinable):
      - period: today | weekly | monthly   (matches TimeFilter)
      - start_date / end_date: YYYY-MM-DD  (overrides period; use for the
        "Custom" range picker on the Expense Details page)
      - category: category id
      - payment_method: Cash | Card | Check | Online | any bank / wallet name
      - search: matches title / vendor / category name
      - page / page_size: standard DRF pagination
    """

    serializer_class = ExpenseSerializer
    pagination_class = ExpensePagination

    def get_permissions(self):
        if self.action in ("list", "retrieve", "summary"):
            return [permissions.IsAuthenticated(), BelongsToRestaurant(), HasRestaurantPermission("expenses.view")()]
        if self.action == "create":
            return [permissions.IsAuthenticated(), BelongsToRestaurant(), HasRestaurantPermission("expenses.create")()]
        if self.action in ("update", "partial_update"):
            return [permissions.IsAuthenticated(), BelongsToRestaurant(), HasRestaurantPermission("expenses.update")()]
        if self.action == "destroy":
            return [permissions.IsAuthenticated(), BelongsToRestaurant(), HasRestaurantPermission("expenses.delete")()]
        return [permissions.IsAuthenticated(), BelongsToRestaurant()]

    def get_queryset(self):
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)
        qs = Expense.objects.select_related("category").filter(
            restaurant=restaurant
        )
        params = self.request.query_params

        period = params.get("period")
        default_start, default_end = _period_range(period) if period else (None, None)
        start = params.get("start_date", default_start)
        end = params.get("end_date", default_end)
        if start:
            qs = qs.filter(date__gte=start)
        if end:
            qs = qs.filter(date__lte=end)

        category_id = params.get("category")
        if category_id:
            qs = qs.filter(category_id=category_id)

        payment_method = params.get("payment_method")
        if payment_method:
            qs = qs.filter(payment_method=payment_method)

        search = params.get("search")
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(vendor__icontains=search)
                | Q(category__name__icontains=search)
            )

        return qs

    def perform_create(self, serializer):
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)
        serializer.save(restaurant=restaurant, created_by=self.request.user)

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """One call that covers SummaryCardRow + CategoryBreakdown: applies
        the same filters as the list endpoint but returns aggregates
        instead of paginated rows."""
        qs = self.get_queryset()

        total_cost = qs.aggregate(total=Sum("amount"))["total"] or 0
        total_cash = qs.filter(payment_method="Cash").aggregate(total=Sum("amount"))["total"] or 0
        # Everything that isn't cash is "bank": the generic Online/Card/Check types
        # AND the restaurant's own bank / wallet names (eSewa, Khalti, ...) that
        # ExpenseModal now saves as payment_method.
        non_cash = qs.exclude(payment_method="Cash")
        total_online = non_cash.aggregate(total=Sum("amount"))["total"] or 0
        bank_rows = (
            non_cash.values("payment_method")
            .annotate(amount=Sum("amount"), count=Count("id"))
            .order_by("-amount")
        )
        bank_data = [
            {"method": row["payment_method"], "amount": float(row["amount"]), "count": row["count"]}
            for row in bank_rows
        ]
        transaction_count = qs.count()
        avg_expense = round(total_cost / transaction_count) if transaction_count else 0

        breakdown = (
            qs.values("category_id", "category__name")
            .annotate(amount=Sum("amount"))
            .order_by("-amount")
        )
        category_data = [
            {
                "categoryId": row["category_id"],
                "category": row["category__name"],
                "amount": row["amount"],
            }
            for row in breakdown
        ]
        top_category = category_data[0]["category"] if category_data else ""

        return Response(
            {
                "totalCost": float(total_cost),
                "totalCash": float(total_cash),
                "totalOnline": float(total_online),
                "bankData": bank_data,
                "transactionCount": transaction_count,
                "avgExpense": avg_expense,
                "topCategory": top_category,
                "categoryData": category_data,
            }
        )