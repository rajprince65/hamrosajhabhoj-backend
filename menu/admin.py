from django.contrib import admin

from .models import Category, MenuItem, MenuItemVariant


class VariantInline(admin.TabularInline):
    model = MenuItemVariant
    extra = 0


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["name", "restaurant", "created_at"]
    list_filter = ["restaurant"]


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = ["name", "restaurant", "category", "base_price", "status", "is_available", "seasonal"]
    list_filter = ["restaurant", "category", "status", "is_available", "seasonal"]
    search_fields = ["name", "short_code"]
    inlines = [VariantInline]