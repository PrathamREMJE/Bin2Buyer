
from django.contrib import admin, messages
from django.http import HttpResponseForbidden, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse

from .models import (
    BuyerOrder,
    BuyerOrderInventoryAllocation,
    Delivery,
    DeliveryEvent,
    BuyerPayment
)
from .forms import (
    BuyerOrderApprovalForm,
    BuyerOrderCancellationForm,
    BuyerOrderRejectionForm,
)
from .services import (
    ORDER_APPROVED,
    ORDER_CANCELLED,
    ORDER_INELIGIBLE,
    ORDER_INSUFFICIENT_STOCK,
    ORDER_INVALID,
    ORDER_NOT_FOUND,
    ORDER_REJECTED,
    ORDER_STALE,
    ORDER_TOTAL_TOO_LARGE,
    ORDER_UNAUTHORIZED,
    approve_buyer_order,
    cancel_buyer_order,
    get_buyer_order_review_snapshot,
    reject_buyer_order,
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

    readonly_fields = tuple(field.name for field in BuyerOrder._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        custom_urls = [
            path(
                "pending-review/",
                self.admin_site.admin_view(self.pending_order_queue),
                name="orders_buyerorder_pending_queue",
            ),
            path(
                "<int:order_id>/review/",
                self.admin_site.admin_view(self.review_pending_order),
                name="orders_buyerorder_review",
            ),
        ]
        return custom_urls + super().get_urls()

    @staticmethod
    def _can_review_buyer_order(request):
        user = request.user
        return (
            user.is_authenticated
            and user.role == "ADMIN"
            and user.status == "ACTIVE"
            and user.is_staff
            and user.has_perm("orders.review_buyer_order")
        )

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["can_review_orders"] = self._can_review_buyer_order(request)
        extra_context["can_assign_delivery"] = (
            request.user.is_authenticated
            and request.user.role == "ADMIN"
            and request.user.status == "ACTIVE"
            and request.user.is_staff
            and request.user.has_perm("orders.assign_buyer_order_driver")
        )
        return super().changelist_view(request, extra_context=extra_context)

    def pending_order_queue(self, request):
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        if not self._can_review_buyer_order(request):
            return self.admin_site.login(request) if not request.user.is_authenticated else self._order_forbidden()

        orders = (
            BuyerOrder.objects
            .filter(order_status="PENDING")
            .select_related("organization", "requested_by", "rate", "rate__material")
            .order_by("order_date", "order_id")
        )
        context = {
            **self.admin_site.each_context(request),
            "title": "Pending buyer order review",
            "orders": orders,
            "opts": self.model._meta,
        }
        return render(request, "admin/orders/buyerorder/pending_queue.html", context)

    def review_pending_order(self, request, order_id):
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self._can_review_buyer_order(request):
            return self.admin_site.login(request) if not request.user.is_authenticated else self._order_forbidden()

        order = get_object_or_404(
            BuyerOrder.objects.select_related(
                "organization",
                "requested_by",
                "rate",
                "rate__material",
                "reviewed_by",
            ),
            pk=order_id,
        )
        approval_form = BuyerOrderApprovalForm(request.POST or None)
        rejection_form = BuyerOrderRejectionForm(request.POST or None)
        cancellation_form = BuyerOrderCancellationForm(request.POST or None)

        if request.method == "POST":
            action = request.POST.get("action")
            if action == "approve":
                if not approval_form.is_valid():
                    return self._render_review(request, order, approval_form, rejection_form, cancellation_form)
                result = approve_buyer_order(
                    order.pk,
                    request.user.pk,
                    approval_form.cleaned_data["approved_quantity"],
                )
            elif action == "reject":
                if not rejection_form.is_valid():
                    return self._render_review(request, order, approval_form, rejection_form, cancellation_form)
                result = reject_buyer_order(
                    order.pk,
                    request.user.pk,
                    rejection_form.cleaned_data["rejection_reason"],
                )
            elif action == "cancel":
                if not cancellation_form.is_valid():
                    return self._render_review(request, order, approval_form, rejection_form, cancellation_form)
                result = cancel_buyer_order(
                    order.pk,
                    request.user.pk,
                    cancellation_form.cleaned_data["cancellation_reason"],
                )
            else:
                return self._order_forbidden()

            if result.outcome == ORDER_APPROVED:
                messages.success(request, f"Order #{order.pk} approved.")
            elif result.outcome == ORDER_REJECTED:
                messages.success(request, f"Order #{order.pk} rejected.")
            elif result.outcome == ORDER_CANCELLED:
                messages.success(request, f"Order #{order.pk} cancelled.")
            elif result.outcome == ORDER_UNAUTHORIZED:
                return self._order_forbidden()
            elif result.outcome == ORDER_STALE:
                messages.warning(request, "This order has already been decided or is no longer eligible.")
            elif result.outcome == ORDER_INSUFFICIENT_STOCK:
                messages.error(request, "There is not enough remaining eligible stock to approve this quantity.")
            elif result.outcome == ORDER_INELIGIBLE:
                messages.error(request, "The order rate or material is no longer eligible.")
            elif result.outcome == ORDER_INVALID:
                messages.error(request, "The order decision is invalid.")
            elif result.outcome == ORDER_TOTAL_TOO_LARGE:
                messages.error(request, "The calculated order total exceeds the supported amount limit.")
            elif result.outcome == ORDER_NOT_FOUND:
                messages.error(request, "The order could not be found.")
            return redirect("admin:orders_buyerorder_pending_queue")

        return self._render_review(request, order, approval_form, rejection_form, cancellation_form)

    def _render_review(self, request, order, approval_form, rejection_form, cancellation_form):
        snapshot = get_buyer_order_review_snapshot(order)
        context = {
            **self.admin_site.each_context(request),
            "title": f"Review Buyer Order #{order.pk}",
            "order": order,
            "snapshot": snapshot,
            "approval_form": approval_form,
            "rejection_form": rejection_form,
            "cancellation_form": cancellation_form,
            "opts": self.model._meta,
            "queue_url": reverse("admin:orders_buyerorder_pending_queue"),
        }
        return render(request, "admin/orders/buyerorder/review.html", context)

    @staticmethod
    def _order_forbidden():
        return HttpResponseForbidden("You are not authorized to review buyer orders.")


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
        'inspected_by',
        'inspected_at',
    )

    list_filter = (
        'buyer_confirmation',
        'delivery_status',
    )

    search_fields = (
        'order__order_id',
        'order__invoice_number',
        'driver__email',
    )

    readonly_fields = tuple(field.name for field in Delivery._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DeliveryEvent)
class DeliveryEventAdmin(admin.ModelAdmin):

    list_display = (
        'id',
        'delivery',
        'event_type',
        'actor',
        'reason',
        'created_at',
    )

    list_filter = (
        'event_type',
        'created_at',
    )

    search_fields = (
        'delivery__order__order_id',
        'actor__email',
        'reason',
    )

    readonly_fields = tuple(field.name for field in DeliveryEvent._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BuyerPayment)
class BuyerPaymentAdmin(admin.ModelAdmin):

    list_display = (
        'payment_id',
        'order',
        'organization',
        'paid_by',
        'collected_by',
        'amount',
        'payment_method',
        'payment_status',
        'payment_date',
        'buyer_confirmed_by',
        'buyer_confirmed_at',
        'verified_by',
        'verified_at',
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
        'collected_by__email',
    )

    readonly_fields = tuple(field.name for field in BuyerPayment._meta.fields)

    def has_view_permission(self, request, obj=None):
        user = request.user
        return (user.is_authenticated and user.role == "ADMIN" and user.status == "ACTIVE"
                and user.is_staff and user.has_perm("orders.verify_buyer_payment"))

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False



@admin.register(BuyerOrderInventoryAllocation)
class BuyerOrderInventoryAllocationAdmin(admin.ModelAdmin):
    list_display = (
        'allocation_id',
        'order',
        'inventory',
        'allocated_quantity',
        'status',
        'allocated_at',
        'released_at',
        'created_by',
    )
    list_filter = ('status', 'allocated_at')
    search_fields = (
        'order__order_id',
        'inventory__inventory_id',
        'created_by__email',
    )
    readonly_fields = tuple(
        field.name
        for field in BuyerOrderInventoryAllocation._meta.fields
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
