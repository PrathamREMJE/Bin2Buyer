
from django.contrib import admin
from .models import BuyerOrganization


@admin.register(BuyerOrganization)
class BuyerOrganizationAdmin(admin.ModelAdmin):

    list_display = (
        'organization_id',
        'company_name',
        'company_email',
        'company_phone',
        'business_type',
        'status',
        'created_at',
    )

    list_filter = (
        'business_type',
        'status',
    )

    search_fields = (
        'company_name',
        'company_email',
        'registration_number',
    )

    ordering = ('organization_id',)

    readonly_fields = (
        'created_at',
    )
