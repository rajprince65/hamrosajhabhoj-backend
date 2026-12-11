from django.contrib import admin

from .models import Expense, ExpenseCategory


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "restaurant", "created_at")
    list_filter = ("restaurant",)
    search_fields = ("name",)


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    list_display = ("title", "restaurant", "category", "amount", "date", "payment_method")
    list_filter = ("restaurant", "category", "payment_method")
    search_fields = ("title", "vendor")
    date_hierarchy = "date"