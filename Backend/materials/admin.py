
from django.contrib import admin
from .models import Material, MaterialRate


@admin.register(Material)
class MaterialAdmin(admin.ModelAdmin):

    list_display = (
        'material_id',
        'material_name',
        'status',
        'created_at',
    )

    list_filter = (
        'status',
    )

    search_fields = (
        'material_name',
    )

    readonly_fields = (
        'created_at',
    )


@admin.register(MaterialRate)
class MaterialRateAdmin(admin.ModelAdmin):

    list_display = (
        'rate_id',
        'material',
        'quality_grade',
        'purchase_rate',
        'selling_rate',
        'status',
        'updated_at',
    )

    list_filter = (
        'material',
        'quality_grade',
        'status',
    )

    search_fields = (
        'material__material_name',
    )

    readonly_fields = (
        'created_at',
        'updated_at',
    )
