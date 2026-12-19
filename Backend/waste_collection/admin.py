import logging

from django.contrib import admin, messages
from django.db.models import Case, IntegerField, Value, When

from .models import Collection, PickupRequest, SellerPayment
from .services import (
    OFFER_AMBIGUOUS_RATE,
    OFFER_AMOUNT_OVERFLOW,
    OFFER_GENERATED,
    OFFER_INELIGIBLE,
    OFFER_MISSING_RATE,
    OFFER_REJECTED_GRADE,
    generate_seller_offer,
    verify_seller_payment,
    SELLER_PAYMENT_VERIFIED_PAID,
    SELLER_PAYMENT_VERIFIED_FAILED,
)


logger = logging.getLogger(__name__)


class InspectionResolutionFilter(admin.SimpleListFilter):
    title = "inspection resolution"
    parameter_name = "inspection_resolution"

    def lookups(self, request, model_admin):
        return (("unresolved", "Unresolved inspections"),)

    def queryset(self, request, queryset):
        if self.value() == "unresolved":
            return queryset.filter(
                collection_status="INSPECTED",
                rate__isnull=True,
                purchase_rate__isnull=True,
                total_amount__isnull=True,
            )
        return queryset


@admin.register(PickupRequest)
class PickupRequestAdmin(admin.ModelAdmin):
    list_display = (
        "request_id",
        "seller",
        "material",
        "estimated_weight",
        "preferred_date",
        "assigned_driver",
        "request_status",
        "created_at",
    )
    list_filter = (
        "request_status",
        "material",
        "preferred_date",
    )
    search_fields = (
        "seller__email",
        "seller__name",
        "pickup_address",
    )
    readonly_fields = ("created_at",)


@admin.register(Collection)
class CollectionAdmin(admin.ModelAdmin):
    list_display = (
        "collection_id",
        "request",
        "seller_name",
        "driver",
        "material_name",
        "actual_weight",
        "quality_grade",
        "rate",
        "purchase_rate",
        "total_amount",
        "seller_offer_status",
        "collection_status",
        "warehouse_verification_status",
        "request_created_at",
        "collection_date",
    )
    list_filter = (
        InspectionResolutionFilter,
        "seller_offer_status",
        "warehouse_verification_status",
        "collection_status",
        "quality_grade",
        "request__material",
    )
    search_fields = (
        "receipt_number",
        "request__request_id",
        "request__seller__email",
        "request__seller__name",
        "request__material__material_name",
        "driver__email",
    )
    readonly_fields = tuple(field.name for field in Collection._meta.fields)
    actions = ("generate_seller_offers",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            "request__seller",
            "request__material",
            "driver",
            "rate",
            "rate__material",
        )

    @admin.display(description="Seller", ordering="request__seller__email")
    def seller_name(self, obj):
        return obj.request.seller

    @admin.display(description="Material", ordering="request__material__material_name")
    def material_name(self, obj):
        return obj.request.material

    @admin.display(description="Pickup created", ordering="request__created_at")
    def request_created_at(self, obj):
        return obj.request.created_at

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Generate seller offers for selected inspections")
    def generate_seller_offers(self, request, queryset):
        counts = {
            OFFER_GENERATED: 0,
            OFFER_MISSING_RATE: 0,
            OFFER_AMBIGUOUS_RATE: 0,
            OFFER_REJECTED_GRADE: 0,
            OFFER_AMOUNT_OVERFLOW: 0,
            OFFER_INELIGIBLE: 0,
            "failures": 0,
        }

        for collection_id in queryset.order_by().values_list("pk", flat=True).iterator():
            try:
                result = generate_seller_offer(collection_id)
            except Exception:
                logger.exception(
                    "Admin offer generation failed for collection %s",
                    collection_id,
                )
                counts["failures"] += 1
                continue

            if result.outcome in counts:
                counts[result.outcome] += 1
            else:
                logger.error(
                    "Offer generation returned an unknown outcome for collection %s",
                    collection_id,
                )
                counts["failures"] += 1

        summary = (
            "Offer generation complete. "
            f"Generated: {counts[OFFER_GENERATED]}; "
            f"missing rate: {counts[OFFER_MISSING_RATE]}; "
            f"ambiguous rate: {counts[OFFER_AMBIGUOUS_RATE]}; "
            f"rejected: {counts[OFFER_REJECTED_GRADE]}; "
            f"amount overflow: {counts[OFFER_AMOUNT_OVERFLOW]}; "
            f"ineligible: {counts[OFFER_INELIGIBLE]}; "
            f"failures: {counts['failures']}."
        )
        self.message_user(
            request,
            summary,
            level=messages.WARNING if counts["failures"] else messages.INFO,
        )


@admin.register(SellerPayment)
class SellerPaymentAdmin(admin.ModelAdmin):
    list_display = (
        "payment_id",
        "collection",
        "seller",
        "amount",
        "payment_method",
        "transaction_reference",
        "payment_status",
        "payment_date",
        "verified_by",
        "verified_at",
    )
    list_filter = (
        "payment_method",
        "payment_status",
        "payment_date",
    )
    search_fields = (
        "seller__email",
        "transaction_reference",
    )
    readonly_fields = tuple(field.name for field in SellerPayment._meta.fields)
    actions = ("verify_selected_as_paid", "mark_selected_as_failed")
    ordering = ("payment_status", "payment_id")

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            "collection__request", "seller", "verified_by"
        ).annotate(
            _review_order=Case(
                When(payment_status="PENDING", then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        ).order_by("_review_order", "payment_id")

    def has_add_permission(self, request):
        return False

    def _can_verify(self, request):
        user = request.user
        return (
            user.is_authenticated
            and user.role == "ADMIN"
            and user.status == "ACTIVE"
            and user.is_staff
            and user.has_perm("waste_collection.change_sellerpayment")
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and self._can_verify(request)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not self._can_verify(request):
            actions.pop("verify_selected_as_paid", None)
            actions.pop("mark_selected_as_failed", None)
        return actions

    def has_delete_permission(self, request, obj=None):
        return False

    def _run_verification_action(self, request, queryset, outcome):
        if not self._can_verify(request):
            self.message_user(request, "You are not authorized to verify seller payments.", messages.ERROR)
            return
        changed = 0
        rejected = 0
        for payment_id in queryset.order_by().values_list("pk", flat=True):
            result = verify_seller_payment(payment_id, request.user.pk, outcome)
            if result.outcome in (SELLER_PAYMENT_VERIFIED_PAID, SELLER_PAYMENT_VERIFIED_FAILED):
                changed += 1
            else:
                rejected += 1
        label = "verified as paid" if outcome == "PAID" else "marked as failed"
        self.message_user(
            request,
            f"{changed} payment(s) {label}; {rejected} unchanged (unauthorized, missing, or no longer pending).",
            messages.WARNING if rejected else messages.SUCCESS,
        )

    @admin.action(description="Verify selected pending payments as PAID")
    def verify_selected_as_paid(self, request, queryset):
        self._run_verification_action(request, queryset, "PAID")

    @admin.action(description="Mark selected pending payments as FAILED")
    def mark_selected_as_failed(self, request, queryset):
        self._run_verification_action(request, queryset, "FAILED")
