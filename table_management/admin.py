from django.contrib import admin

from .models import Floor, Table


class TableInline(admin.TabularInline):
    model = Table
    extra = 0


@admin.register(Floor)
class FloorAdmin(admin.ModelAdmin):
    list_display = ["name", "created_at"]
    inlines = [TableInline]


@admin.register(Table)
class TableAdmin(admin.ModelAdmin):
    list_display = ["name", "floor", "created_at"]
    list_filter = ["floor"]