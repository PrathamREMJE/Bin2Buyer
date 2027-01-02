import logging

from django.contrib import admin, messages
from django.db.models import Case, IntegerField, Value, When
from django.http import HttpResponseForbidden, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse

from .forms import WarehouseRejectionForm
from .models import Collection, PickupRequest, SellerPayment
from .services import (
    OFFER_AMBIGUOUS_RATE,
    OFFER_AMOUNT_OVERFLOW,
    OFFER_GENERATED,
    OFFER_INELIGIBLE,
    OFFER_MISSING_RATE,
    OFFER_REJECTED_GRADE,
    WAREHOUSE_APPROVED,
    WAREHOUSE_REJECTED,
    WAREHOUSE_STALE,
    WAREHOUSE_UNAUTHORIZED,
    WAREHOUSE_INELIGIBLE,
    WAREHOUSE_INVALID,
    approve_warehouse_collection,
    generate_seller_offer,
    reject_warehouse_collection,
    verify_seller_payment,
    SELLER_PAYMENT_VERIFIED_PAID,
    SELLER_PAYMENT_VERIFIED_FAILED,
    SELLER_PAYMENT_VERIFY_INVENTORY_FAILED,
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
    change_list_template = "admin/waste_collection/collection/change_list.html"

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
        "warehouse_reviewed_by",
        "warehouse_reviewed_at",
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
            "warehouse_reviewed_by",
        )

    def get_urls(self):
        custom_urls = [
            path(
                "warehouse-review/",
                self.admin_site.admin_view(self.warehouse_review_queue),
                name="waste_collection_collection_warehouse_queue",
            ),
            path(
                "warehouse-review/<int:collection_id>/",
                self.admin_site.admin_view(self.warehouse_review),
                name="waste_collection_collection_warehouse_review",
            ),
        ]
        return custom_urls + super().get_urls()

    @staticmethod
    def _can_review_warehouse(request):
        user = request.user
        return (
            user.is_authenticated
            and user.role == "ADMIN"
            and user.status == "ACTIVE"
            and user.is_staff
            and user.has_perm("waste_collection.verify_warehouse_collection")
        )

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["can_review_warehouse"] = self._can_review_warehouse(request)
        return super().changelist_view(request, extra_context=extra_context)

    def has_view_permission(self, request, obj=None):
        return (
            super().has_view_permission(request, obj)
            or self._can_review_warehouse(request)
        )

    def warehouse_review_queue(self, request):
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        if not self._can_review_warehouse(request):
            return self.admin_site.login(request) if not request.user.is_authenticated else self._warehouse_forbidden()
        collections = (
            Collection.objects.filter(
                collection_status="WAREHOUSE_PENDING",
                warehouse_verification_status="PENDING",
                seller_offer_status="ACCEPTED",
                request__request_status="COMPLETED",
            )
            .select_related("request__seller", "request__material", "rate", "driver")
            .order_by("collection_date", "collection_id")
        )
        context = {
            **self.admin_site.each_context(request),
            "title": "Warehouse review queue",
            "collections": collections,
            "opts": self.model._meta,
        }
        return render(request, "admin/waste_collection/collection/warehouse_queue.html", context)

    def warehouse_review(self, request, collection_id):
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self._can_review_warehouse(request):
            return self.admin_site.login(request) if not request.user.is_authenticated else self._warehouse_forbidden()
        collection = get_object_or_404(
            Collection.objects.select_related(
                "request__seller", "request__material", "driver", "rate__material",
                "warehouse_reviewed_by",
            ),
            pk=collection_id,
        )
        rejection_form = WarehouseRejectionForm(request.POST or None)
        if request.method == "POST":
            action = request.POST.get("action")
            if action == "approve":
                result = approve_warehouse_collection(collection.pk, request.user.pk)
            elif action == "reject":
                if not rejection_form.is_valid():
                    return self._render_warehouse_review(request, collection, rejection_form)
                result = reject_warehouse_collection(
                    collection.pk,
                    request.user.pk,
                    rejection_form.cleaned_data["rejection_reason"],
                )
            else:
                return self._warehouse_forbidden()

            if result.outcome == WAREHOUSE_APPROVED:
                messages.success(
                    request,
                    f"Collection #{collection.pk} verified. Inventory will be added after seller payment is confirmed.",
                )
                return redirect("admin:waste_collection_collection_warehouse_queue")
            if result.outcome == WAREHOUSE_REJECTED:
                messages.success(request, f"Collection #{collection.pk} rejected.")
                return redirect("admin:waste_collection_collection_warehouse_queue")
            if result.outcome == WAREHOUSE_STALE:
                messages.warning(request, "This collection has already been decided or is no longer pending.")
            elif result.outcome == WAREHOUSE_UNAUTHORIZED:
                return self._warehouse_forbidden()
            elif result.outcome == WAREHOUSE_INELIGIBLE:
                messages.error(request, "This collection is missing valid persisted offer data and cannot be approved.")
            elif result.outcome == WAREHOUSE_INVALID:
                messages.error(request, "The warehouse decision is invalid. Enter a rejection reason and try again.")
            else:
                messages.error(request, "The collection could not be found.")
            return redirect("admin:waste_collection_collection_warehouse_queue")

        return self._render_warehouse_review(request, collection, rejection_form)

    def _render_warehouse_review(self, request, collection, rejection_form):
        context = {
            **self.admin_site.each_context(request),
            "title": f"Review Collection #{collection.pk}",
            "collection": collection,
            "rejection_form": rejection_form,
            "opts": self.model._meta,
            "queue_url": reverse("admin:waste_collection_collection_warehouse_queue"),
        }
        return render(request, "admin/waste_collection/collection/warehouse_review.html", context)

    @staticmethod
    def _warehouse_forbidden():
        return HttpResponseForbidden("You are not authorized to review warehouse collections.")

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
        "submitted_by",
        "submitted_at",
        "seller_confirmed_at",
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
            "collection__request", "seller", "submitted_by", "verified_by"
        ).annotate(
            _review_order=Case(
            When(payment_status__in=("PENDING_SELLER_CONFIRMATION", "DISPUTED"), then=Value(0)),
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
        inventory_failed = 0
        for payment_id in queryset.order_by().values_list("pk", flat=True):
            result = verify_seller_payment(payment_id, request.user.pk, outcome)
            if result.outcome in (SELLER_PAYMENT_VERIFIED_PAID, SELLER_PAYMENT_VERIFIED_FAILED):
                changed += 1
            elif result.outcome == SELLER_PAYMENT_VERIFY_INVENTORY_FAILED:
                inventory_failed += 1
            else:
                rejected += 1
        label = "verified as paid" if outcome == "PAID" else "marked as failed"
        if inventory_failed:
            self.message_user(
                request,
                f"{inventory_failed} payment(s) were not changed because inventory creation failed; "
                "retry after resolving the inventory issue.",
                messages.ERROR,
            )
        self.message_user(
            request,
            f"{changed} payment(s) {label}; {rejected} unchanged (unauthorized, missing, or not awaiting review).",
            messages.WARNING if rejected else messages.SUCCESS,
        )

    @admin.action(description="Resolve selected pending or disputed payments as received")
    def verify_selected_as_paid(self, request, queryset):
        self._run_verification_action(request, queryset, "PAID")

    @admin.action(description="Resolve selected pending or disputed payments as failed")
    def mark_selected_as_failed(self, request, queryset):
        self._run_verification_action(request, queryset, "FAILED")
