
from django.contrib import admin
from .models import PickupRequest, Collection, SellerPayment


@admin.register(PickupRequest)
class PickupRequestAdmin(admin.ModelAdmin):

    list_display = (
        'request_id',
        'seller',
        'material',
        'estimated_weight',
        'preferred_date',
        'assigned_driver',
        'request_status',
        'created_at',
    )

    list_filter = (
        'request_status',
        'material',
        'preferred_date',
    )

    search_fields = (
        'seller__email',
        'seller__name',
        'pickup_address',
    )

    readonly_fields = (
        'created_at',
    )


@admin.register(Collection)
class CollectionAdmin(admin.ModelAdmin):

    list_display = (
        'collection_id',
        'request',
        'driver',
        'actual_weight',
        'quality_grade',
        'total_amount',
        'seller_offer_status',
        'warehouse_verification_status',
        'collection_status',
    )

    list_filter = (
        'seller_offer_status',
        'warehouse_verification_status',
        'collection_status',
        'quality_grade',
    )

    search_fields = (
        'receipt_number',
        'request__seller__email',
        'driver__email',
    )


@admin.register(SellerPayment)
class SellerPaymentAdmin(admin.ModelAdmin):

    list_display = (
        'payment_id',
        'collection',
        'seller',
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
        'seller__email',
        'transaction_reference',
    )
