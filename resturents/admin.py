from django.contrib import admin

from .models import Restaurant, BankQrCode


class BankQrCodeInline(admin.TabularInline):
    model = BankQrCode
    extra = 1


@admin.register(Restaurant)
class RestaurantAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "slug", "printer_width", "created_at"]
    list_filter = ["printer_width"]
    search_fields = ["name", "code", "owner_name", "contact_email"]
    prepopulated_fields = {"slug": ("name",)}
    inlines = [BankQrCodeInline]