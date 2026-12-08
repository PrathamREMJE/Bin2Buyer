
from django.contrib import admin
from .models import Reports


@admin.register(Reports)
class ReportsAdmin(admin.ModelAdmin):

    list_display = (
        'report_id',
        'generated_by',
        'organization',
        'report_type',
        'start_date',
        'end_date',
        'generated_at',
    )

    list_filter = (
        'report_type',
        'generated_at',
    )

    search_fields = (
        'generated_by__email',
        'organization__company_name',
        'remarks',
    )

    readonly_fields = (
        'generated_at',
    )
