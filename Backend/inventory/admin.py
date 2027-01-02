
from django.contrib import admin
from .models import Inventory


@admin.register(Inventory)
class InventoryAdmin(admin.ModelAdmin):

    list_display = (
        'inventory_id',
        'rate',
        'available_quantity',
        'reserved_quantity',
        'last_updated',
    )

    search_fields = (
        'rate__material__material_name',
    )

    list_filter = (
        'rate__quality_grade',
    )

    readonly_fields = tuple(field.name for field in Inventory._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
