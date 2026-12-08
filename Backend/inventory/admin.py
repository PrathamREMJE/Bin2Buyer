
from django.contrib import admin
from .models import Inventory


@admin.register(Inventory)
class InventoryAdmin(admin.ModelAdmin):

    list_display = (
        'inventory_id',
        'rate',
        'available_quantity',
        'last_updated',
    )

    search_fields = (
        'rate__material__material_name',
    )

    list_filter = (
        'rate__quality_grade',
    )

    readonly_fields = (
        'last_updated',
    )
