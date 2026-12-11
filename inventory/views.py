from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, F, Min, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from menu.models import MenuItem, MenuItemVariant
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user
from resturents.mixins import TenantScopedQuerysetMixin
from . import services
from .models import (
    ConsumptionRecord, StockBatch, StockCategory, StockCount, StockCountItem, StockCountStatus, StockItem,
    StockLog, Wastage,
)
from .serializers import (
    ConsumptionCreateSerializer, ConsumptionRecordSerializer, DailyStockSummarySerializer,
    MenuItemRecipeSerializer, MenuItemRecipeUpdateSerializer, MenuItemVariantIngredientSerializer,
    MenuItemVariantIngredientsUpdateSerializer, StockCategorySerializer, StockCorrectionSerializer,
    StockCountEntrySerializer, StockCountSerializer,
    StockItemSerializer, StockLogSerializer,
    WastageCreateSerializer, WastageRecordSerializer,
)
from .services import InsufficientStockError


class StockCategoryViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    serializer_class = StockCategorySerializer
    queryset = StockCategory.objects.all()

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]
        if self.action == "create":
            return [IsAuthenticated(), HasRestaurantPermission("inventory.create")()]
        if self.action in ("update", "partial_update", "destroy"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.update")()]
        return [IsAuthenticated()]

    def get_queryset(self):
        return super().get_queryset().annotate(item_count=Count("stock_items")).order_by("name")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.stock_items.exists():
            return Response(
                {"detail": "Cannot delete a category that still has stock items."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)


class StockItemViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    serializer_class = StockItemSerializer
    queryset = StockItem.objects.select_related("category")

    def get_permissions(self):
        if self.action in ("list", "retrieve", "daily_history"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]
        if self.action == "create":
            return [IsAuthenticated(), HasRestaurantPermission("inventory.create")()]
        if self.action in ("update", "partial_update", "destroy"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.update")()]
        if self.action in ("restock", "remove_batch", "clear_expired", "correct_stock"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.adjust")()]
        return [IsAuthenticated()]

    def get_queryset(self):
        qs = super().get_queryset().annotate(
            computed_quantity=Coalesce(Sum("batches__quantity"), Decimal("0")),
            computed_earliest_expiry=Min("batches__expiry_date", filter=Q(batches__expiry_date__isnull=False)),
        )
        params = self.request.query_params
        if search := params.get("search"):
            qs = qs.filter(Q(name__icontains=search) | Q(supplier__icontains=search))
        if category := params.get("category"):
            qs = qs.filter(category_id=category)
        if status_filter := params.get("status"):
            if status_filter == "low":
                qs = qs.filter(computed_quantity__lte=F("threshold"))
            elif status_filter == "medium":
                qs = qs.filter(computed_quantity__gt=F("threshold"), computed_quantity__lte=F("medium_threshold"))
            elif status_filter == "ok":
                qs = qs.filter(computed_quantity__gt=F("medium_threshold"))
        if expiry_filter := params.get("expiry"):
            today = timezone.localdate()
            if expiry_filter == "expired":
                qs = qs.filter(computed_earliest_expiry__lt=today)
            elif expiry_filter == "expiring":
                qs = qs.filter(computed_earliest_expiry__gte=today, computed_earliest_expiry__lte=today + timedelta(days=7))
        return qs.order_by("name")

    @action(detail=True, methods=["post"])
    def restock(self, request, pk=None):
        item = self.get_object()
        qty = Decimal(str(request.data.get("qty", 0)))
        if qty <= 0:
            return Response({"qty": "Must be greater than 0."}, status=400)
        cost = request.data.get("cost")
        services.restock(item, qty, expiry_date=request.data.get("expiry") or None,
                          cost=Decimal(str(cost)) if cost else None)
        return Response(self.get_serializer(self.get_queryset().get(pk=item.pk)).data)

    @action(detail=True, methods=["delete"], url_path="batches/(?P<batch_id>[^/.]+)")
    def remove_batch(self, request, pk=None, batch_id=None):
        item = self.get_object()
        batch = StockBatch.objects.filter(pk=batch_id, stock_item=item).first()
        if not batch:
            return Response(status=404)
        services.remove_batch(batch)
        return Response(self.get_serializer(self.get_queryset().get(pk=item.pk)).data)

    @action(detail=True, methods=["post"], url_path="clear-expired")
    def clear_expired(self, request, pk=None):
        services.clear_expired_batches(self.get_object())
        return Response(self.get_serializer(self.get_queryset().get(pk=pk)).data)

    @action(detail=True, methods=["get"], url_path="daily-history")
    def daily_history(self, request, pk=None):
        """GET /stock-items/{id}/daily-history/?from=2026-09-01&to=2026-09-17
        Per-day opening/added/used/waste/adjustment/closing stock, derived
        from this item's StockLog rows — see services.daily_stock_history().
        Defaults to the last 7 days (inclusive of today) if from/to are
        omitted.
        """
        item = self.get_object()
        today = timezone.localdate()

        date_to = parse_date(request.query_params.get("to", "")) or today
        date_from = parse_date(request.query_params.get("from", "")) or (date_to - timedelta(days=6))
        if date_from > date_to:
            return Response({"detail": "'from' must be on or before 'to'."}, status=400)

        days = services.daily_stock_history(item, date_from, date_to)
        return Response(DailyStockSummarySerializer(days, many=True).data)

    @action(detail=True, methods=["post"], url_path="correct-stock")
    def correct_stock(self, request, pk=None):
        """POST /stock-items/{id}/correct-stock/ {"newQuantity": ..., "reason": ...}
        Admin directly sets what the system stock should be — e.g. after
        noticing it doesn't match what's actually on the shelf/in the
        machine. Logged as a single ADJUSTMENT (see services.correct_stock)
        rather than a physical-count workflow; returns 200 with the
        item unchanged if newQuantity already matches current stock.
        """
        item = self.get_object()
        in_serializer = StockCorrectionSerializer(data=request.data)
        in_serializer.is_valid(raise_exception=True)
        services.correct_stock(
            item,
            new_quantity=in_serializer.validated_data["new_quantity"],
            reason=in_serializer.validated_data.get("reason", ""),
            corrected_by=request.user,
        )
        return Response(self.get_serializer(self.get_queryset().get(pk=item.pk)).data)


# ─── Recipes (MenuItem + its inventory ingredient rows) ─────────────────────
#
# There is no standalone Recipe model/viewset. The "Recipe" the Edit Recipe
# modal works with is a `menu.MenuItem` (name/category/sellingPrice/
# description/yield) plus its `MenuItemIngredient` rows. These two views
# live in the inventory app (rather than the menu app) because that's
# where the ingredient models already live, and they reach into
# menu.MenuItem directly the same way services.py/serializers.py already
# do elsewhere in this app.

class MenuItemRecipeView(APIView):
    """GET  /api/menu-items/{id}/recipe/  — the assembled recipe view.
    PUT   /api/menu-items/{id}/recipe/  — partial-update any recipe-card
    fields and/or replace the whole ingredient list in one call, exactly
    matching what the Edit Recipe modal submits on Save."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("inventory.update")()]

    def _get_menu_item(self, request, menu_item_id):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        return get_object_or_404(
            MenuItem.objects.select_related("category").prefetch_related("ingredients__stock_item"),
            pk=menu_item_id, restaurant=restaurant,
        )

    def get(self, request, menu_item_id):
        menu_item = self._get_menu_item(request, menu_item_id)
        return Response(MenuItemRecipeSerializer(menu_item, context={"request": request}).data)

    def put(self, request, menu_item_id):
        menu_item = self._get_menu_item(request, menu_item_id)
        in_serializer = MenuItemRecipeUpdateSerializer(
            menu_item, data=request.data, context={"request": request}
        )
        in_serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            in_serializer.save()
        menu_item = self._get_menu_item(request, menu_item_id)  # refetch with fresh ingredients
        return Response(MenuItemRecipeSerializer(menu_item, context={"request": request}).data)


class MenuItemVariantRecipeView(APIView):
    """GET  /api/menu-item-variants/{id}/recipe/  — this variant's own
    ingredient override list (empty means "inherit the parent MenuItem's
    recipe", see services._resolve_recipe).
    PUT   /api/menu-item-variants/{id}/recipe/  — replace that override
    list wholesale. Send an empty list to clear the override and fall back
    to the base recipe again."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("inventory.update")()]

    def _get_variant(self, request, variant_id):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        return get_object_or_404(
            MenuItemVariant.objects.select_related("menu_item").prefetch_related("ingredients__stock_item"),
            pk=variant_id, menu_item__restaurant=restaurant,
        )

    def get(self, request, variant_id):
        variant = self._get_variant(request, variant_id)
        return Response({
            "ingredients": MenuItemVariantIngredientSerializer(variant.ingredients.all(), many=True).data,
        })

    def put(self, request, variant_id):
        variant = self._get_variant(request, variant_id)
        in_serializer = MenuItemVariantIngredientsUpdateSerializer(
            variant, data=request.data, context={"request": request}
        )
        in_serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            in_serializer.save()
        variant = self._get_variant(request, variant_id)
        return Response({
            "ingredients": MenuItemVariantIngredientSerializer(variant.ingredients.all(), many=True).data,
        })


class ConsumptionViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """Inventory's own record of ingredient consumption caused by a sale.
    Not the sale itself — see ConsumptionRecord's docstring in models.py.
    Once the `orders` app exists, it should generally call
    `services.record_consumption(...)` directly in-process when a sale is
    finalized; this REST endpoint stays available for anything outside
    that process (a POS client, manual testing, etc.), passing along
    orderId/orderItemId so the two apps' records can be cross-referenced."""
    queryset = ConsumptionRecord.objects.prefetch_related("deductions")
    serializer_class = ConsumptionRecordSerializer
    http_method_names = ["get", "post", "head"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("inventory.adjust")()]

    def create(self, request, *args, **kwargs):
        in_serializer = ConsumptionCreateSerializer(data=request.data, context={"request": request})
        in_serializer.is_valid(raise_exception=True)
        try:
            result = services.record_consumption(
                menu_item=in_serializer.validated_data["menu_item"],
                variant=in_serializer.validated_data.get("variant"),
                quantity_sold=in_serializer.validated_data["quantity_sold"],
                order_id=in_serializer.validated_data.get("order_id"),
                order_item_id=in_serializer.validated_data.get("order_item_id"),
                recorded_by=request.user,
            )
        except InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        return Response(ConsumptionRecordSerializer(result.consumption).data, status=201)


class WastageViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """End-of-day/shift wastage entries. Same recipe-driven deduction as a
    sale, but kept on its own model — never touches ConsumptionRecord or
    anything the orders app owns — so sales figures stay untouched."""
    queryset = Wastage.objects.prefetch_related("deductions")
    serializer_class = WastageRecordSerializer
    http_method_names = ["get", "post", "head"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("inventory.adjust")()]

    def create(self, request, *args, **kwargs):
        in_serializer = WastageCreateSerializer(data=request.data, context={"request": request})
        in_serializer.is_valid(raise_exception=True)
        try:
            result = services.record_wastage(
                menu_item=in_serializer.validated_data["menu_item"],
                variant=in_serializer.validated_data.get("variant"),
                quantity_wasted=in_serializer.validated_data["quantity_wasted"],
                reason=in_serializer.validated_data.get("reason", ""),
                recorded_by=request.user,
            )
        except InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)
        return Response(WastageRecordSerializer(result.wastage).data, status=201)


class StockCountViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """Periodic physical stock count — not meant to run every day.
    POST creates a draft with a system-quantity snapshot of every stock
    item; PATCH .../counts/ fills in actual quantities a few at a time;
    POST .../confirm/ turns the variance on each counted row into a
    StockAdjustment log (and, for surpluses, a new batch)."""
    queryset = StockCount.objects.prefetch_related("items")
    serializer_class = StockCountSerializer
    http_method_names = ["get", "post", "patch", "head"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("inventory.adjust")()]

    def create(self, request, *args, **kwargs):
        stock_count = services.start_stock_count(
            restaurant=self._get_restaurant(),
            notes=request.data.get("notes", ""),
            created_by=request.user,
        )
        return Response(self.get_serializer(stock_count).data, status=201)

    @action(detail=True, methods=["patch"], url_path="counts")
    def update_counts(self, request, pk=None):
        stock_count = self.get_object()
        if stock_count.status != StockCountStatus.DRAFT:
            return Response({"detail": "Stock count already confirmed."}, status=400)

        entries = StockCountEntrySerializer(data=request.data, many=True, context={"request": request})
        entries.is_valid(raise_exception=True)

        by_item_id = {entry["stock_item"].id: entry for entry in entries.validated_data}
        rows = list(stock_count.items.filter(stock_item_id__in=by_item_id.keys()))
        for row in rows:
            entry = by_item_id[row.stock_item_id]
            row.actual_quantity = entry["actual_quantity"]
            row.reason = entry.get("reason", "")
            row.note = entry.get("note", "")
        if rows:
            StockCountItem.objects.bulk_update(rows, ["actual_quantity", "reason", "note"])
        return Response(self.get_serializer(stock_count).data)

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        stock_count = self.get_object()
        if stock_count.status != StockCountStatus.DRAFT:
            return Response({"detail": "Stock count already confirmed."}, status=400)
        services.confirm_stock_count(stock_count, confirmed_by=request.user)
        return Response(self.get_serializer(self.get_queryset().get(pk=stock_count.pk)).data)


class StockLogViewSet(TenantScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = StockLog.objects.all()
    serializer_class = StockLogSerializer

    def get_permissions(self):
        return [IsAuthenticated(), HasRestaurantPermission("inventory.view")()]

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        if search := params.get("search"):
            qs = qs.filter(Q(stock_item_name__icontains=search) | Q(reason__icontains=search))
        if (t := params.get("type")) and t != "all":
            qs = qs.filter(type=t)
        return qs