from django.contrib import admin

from .models import (
    ConsumptionDeduction, ConsumptionRecord, MenuItemIngredient, MenuItemVariantIngredient,
    StockBatch, StockCategory, StockCount, StockCountItem, StockItem, StockLog,
    Wastage, WastageDeduction,
)

admin.site.register(StockCategory)
admin.site.register(StockItem)
admin.site.register(StockBatch)
admin.site.register(MenuItemIngredient)
admin.site.register(MenuItemVariantIngredient)
admin.site.register(ConsumptionRecord)
admin.site.register(ConsumptionDeduction)
admin.site.register(StockLog)
admin.site.register(Wastage)
admin.site.register(WastageDeduction)
admin.site.register(StockCount)
admin.site.register(StockCountItem)