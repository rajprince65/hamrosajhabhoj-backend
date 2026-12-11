from django.contrib import admin

from .models import Guest, Room, RoomSettings, RoomStatusLog, RoomType


@admin.register(RoomSettings)
class RoomSettingsAdmin(admin.ModelAdmin):
    list_display = ["restaurant", "default_checkout_time", "updated_at"]


@admin.register(RoomType)
class RoomTypeAdmin(admin.ModelAdmin):
    list_display  = ["name", "restaurant", "default_rate_mode", "daily_rate", "hourly_rate", "is_active"]
    list_filter   = ["restaurant", "default_rate_mode", "is_active"]
    search_fields = ["name"]


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display  = ["room_number", "restaurant", "room_type", "status", "floor_or_wing", "is_active"]
    list_filter   = ["restaurant", "status", "is_active"]
    search_fields = ["room_number", "floor_or_wing"]
    list_select_related = ["room_type", "restaurant"]


@admin.register(RoomStatusLog)
class RoomStatusLogAdmin(admin.ModelAdmin):
    list_display = ["room", "from_status", "to_status", "reason", "changed_by", "changed_at"]
    list_filter  = ["to_status"]
    search_fields = ["room__room_number"]
    readonly_fields = ["room", "from_status", "to_status", "reason", "changed_by", "changed_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Guest)
class GuestAdmin(admin.ModelAdmin):
    list_display  = ["full_name", "phone", "nationality", "id_type", "id_number", "restaurant", "created_at"]
    list_filter   = ["restaurant", "id_type", "nationality"]
    search_fields = ["full_name", "phone", "id_number"]


from .models import ExtraService, Stay, StayCharge, StayPayment, StaySegment


@admin.register(ExtraService)
class ExtraServiceAdmin(admin.ModelAdmin):
    list_display  = ["name", "restaurant", "default_price", "is_active"]
    list_filter   = ["restaurant", "is_active"]
    search_fields = ["name"]


@admin.register(Stay)
class StayAdmin(admin.ModelAdmin):
    list_display  = ["id", "guest", "restaurant", "status", "rate_mode", "check_in_at", "check_out_at"]
    list_filter   = ["restaurant", "status", "rate_mode"]
    search_fields = ["guest__full_name", "guest__phone"]


@admin.register(StaySegment)
class StaySegmentAdmin(admin.ModelAdmin):
    list_display = ["stay", "room_number_snapshot", "rate_mode_snapshot", "rate_snapshot", "started_at", "ended_at"]


@admin.register(StayCharge)
class StayChargeAdmin(admin.ModelAdmin):
    list_display = ["stay", "kind", "description", "amount", "voided", "created_at"]
    list_filter  = ["kind", "voided"]


@admin.register(StayPayment)
class StayPaymentAdmin(admin.ModelAdmin):
    list_display = ["stay", "amount", "method", "digital_provider", "recorded_at"]
    list_filter  = ["method"]


from .models import InvoiceCounter, StayInvoice, StayInvoiceLine, StayOrder


@admin.register(StayOrder)
class StayOrderAdmin(admin.ModelAdmin):
    list_display = ["stay", "order_no_snapshot", "posted_to_folio", "posted_at"]


@admin.register(InvoiceCounter)
class InvoiceCounterAdmin(admin.ModelAdmin):
    list_display = ["restaurant", "last_value"]


@admin.register(StayInvoice)
class StayInvoiceAdmin(admin.ModelAdmin):
    list_display = ["invoice_code", "guest_name_snapshot", "room_numbers_snapshot", "grand_total", "due_amount", "created_at"]
    search_fields = ["invoice_code", "guest_name_snapshot", "guest_phone_snapshot"]


@admin.register(StayInvoiceLine)
class StayInvoiceLineAdmin(admin.ModelAdmin):
    list_display = ["invoice", "kind", "description", "quantity", "amount"]
