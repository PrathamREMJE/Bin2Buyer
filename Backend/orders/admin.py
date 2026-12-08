
from django.contrib import admin

from .models import (
    BuyerOrder,
    Delivery,
    BuyerPayment
)


@admin.register(BuyerOrder)
class BuyerOrderAdmin(admin.ModelAdmin):

    list_display = (
        'order_id',
        'organization',
        'requested_by',
        'rate',
        'requested_quantity',
        'approved_quantity',
        'total_amount',
        'order_status',
        'order_date',
    )

    list_filter = (
        'order_status',
        'order_date',
    )

    search_fields = (
        'invoice_number',
        'organization__company_name',
        'requested_by__email',
    )

    readonly_fields = (
        'order_date',
    )


@admin.register(Delivery)
class DeliveryAdmin(admin.ModelAdmin):

    list_display = (
        'delivery_id',
        'order',
        'driver',
        'delivered_quantity',
        'buyer_confirmation',
        'delivery_status',
        'delivery_date',
    )

    list_filter = (
        'buyer_confirmation',
        'delivery_status',
    )

    search_fields = (
        'order__invoice_number',
        'driver__email',
    )


@admin.register(BuyerPayment)
class BuyerPaymentAdmin(admin.ModelAdmin):

    list_display = (
        'payment_id',
        'order',
        'organization',
        'paid_by',
        'amount',
        'payment_method',
        'payment_status',
        'payment_date',
    )

    list_filter = (
        'payment_method',
        'payment_status',
        'payment_date',
    )

    search_fields = (
        'transaction_reference',
        'organization__company_name',
        'paid_by__email',
    )
