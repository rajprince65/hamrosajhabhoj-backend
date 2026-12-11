from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    ConsumptionViewSet, MenuItemRecipeView, MenuItemVariantRecipeView, StockCategoryViewSet, StockCountViewSet,
    StockItemViewSet, StockLogViewSet, WastageViewSet,
)

router = DefaultRouter()
router.register(r"stock-categories", StockCategoryViewSet, basename="stock-category")
router.register(r"stock-items", StockItemViewSet, basename="stock-item")
router.register(r"stock-consumption", ConsumptionViewSet, basename="stock-consumption")
router.register(r"wastage", WastageViewSet, basename="wastage")
router.register(r"stock-counts", StockCountViewSet, basename="stock-count")
router.register(r"stock-logs", StockLogViewSet, basename="stock-log")

urlpatterns = router.urls + [
    # menu.MenuItem's `id` is a plain AutoField (int), not a UUID like the
    # inventory models — hence <int:...> here vs <uuid:...> everywhere else.
    path("menu-items/<int:menu_item_id>/recipe/", MenuItemRecipeView.as_view(), name="menu-item-recipe"),
    path(
        "menu-item-variants/<int:variant_id>/recipe/",
        MenuItemVariantRecipeView.as_view(),
        name="menu-item-variant-recipe",
    ),
]