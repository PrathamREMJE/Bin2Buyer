from django.contrib import admin, messages
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import get_object_or_404, redirect, render
from django.http import Http404, HttpResponseForbidden
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from accounts.permissions import buyer_object_404, buyer_required
from .forms import (BuyerOrderForm, DriverAssignmentForm, DeliveryRejectionForm,
                    DeliverySubmissionForm, BuyerInspectionRejectionForm,
                    BuyerPaymentSubmissionForm, BuyerRejectedRedispatchForm,
                    BuyerRejectedReturnForm)
from .models import BuyerOrder, Delivery, BuyerPayment
from .services import (create_pending_order, eligible_catalogue, assign_order_driver,
                       driver_assignment_decision, submit_delivery, inspect_delivery,
                       DELIVERY_OK, submit_buyer_payment, BUYER_PAYMENT_RECORDED,
                       verify_buyer_payment, BUYER_PAYMENT_VERIFIED_PAID,
                       BUYER_PAYMENT_VERIFIED_FAILED, redispatch_buyer_rejected_delivery,
                       return_buyer_rejected_delivery, DELIVERY_RETURNED_CANCELLED)


def _admin_can_assign(user):
    return (user.is_authenticated and user.is_staff and user.status == "ACTIVE"
            and user.role == "ADMIN" and user.has_perm("orders.assign_buyer_order_driver"))


def _active_driver(user):
    return (
        user.is_authenticated
        and not user.is_staff
        and user.status == "ACTIVE"
        and user.role == "DRIVER"
    )


@buyer_required
def buyer_catalogue(request):
    catalogue = eligible_catalogue()
    search = request.GET.get("q", "").strip()
    grade = request.GET.get("grade", "").strip()
    if search:
        catalogue = [
            item for item in catalogue
            if search.lower() in item["rate"].material.material_name.lower()
            or search.lower() in item["rate"].quality_grade.lower()
        ]
    if grade:
        catalogue = [item for item in catalogue if item["rate"].quality_grade == grade]

    return render(
        request,
        "buyer/catalogue.html",
        {
            "catalogue": catalogue,
            "search": search,
            "grade": grade,
            "grades": sorted({item["rate"].quality_grade for item in eligible_catalogue()}),
        },
    )


@buyer_required
def buyer_order_list(request):
    orders = (
        BuyerOrder.objects.filter(organization=request.buyer_organization)
        .select_related("rate", "rate__material", "requested_by")
        .order_by("-order_date")
    )
    status = request.GET.get("status", "").strip()
    if status in dict(BuyerOrder.STATUS_CHOICES):
        orders = orders.filter(order_status=status)
    return render(
        request,
        "buyer/order_list.html",
        {
            "orders": orders,
            "status": status,
            "status_choices": BuyerOrder.STATUS_CHOICES,
        },
    )


@buyer_required
@require_http_methods(["GET", "POST"])
def buyer_order_create(request):
    if request.method == "POST":
        form = BuyerOrderForm(request.POST)
        if form.is_valid():
            order, error = create_pending_order(
                user=request.user,
                organization=request.buyer_organization,
                rate=form.cleaned_data["rate"],
                requested_quantity=form.cleaned_data["requested_quantity"],
                delivery_address=form.cleaned_data["delivery_address"],
                instructions=form.cleaned_data["instructions"],
            )
            if error:
                form.add_error("requested_quantity", error)
            else:
                messages.success(request, f"Order #{order.order_id} was created and is pending approval.")
                return redirect("buyer-order-detail", order_id=order.order_id)
    else:
        initial = {}
        rate_id = request.GET.get("rate", "").strip()
        if rate_id.isdigit():
            initial["rate"] = int(rate_id)
        form = BuyerOrderForm(initial=initial)
    return render(request, "buyer/order_create.html", {"form": form})


@buyer_required
def buyer_order_detail(request, order_id):
    order = buyer_object_404(
        BuyerOrder.objects.select_related("rate", "rate__material", "requested_by", "assigned_driver"),
        organization=request.buyer_organization,
        order_id=order_id,
    )
    payments = order.payments.order_by("-payment_id")
    return render(request, "buyer/order_detail.html", {"order": order, "payments": payments})


@buyer_required
def buyer_order_invoice(request, order_id):
    order = buyer_object_404(
        BuyerOrder.objects.select_related(
            "organization", "rate", "rate__material", "delivery", "delivery__inspected_by", "delivery__driver"
        ).filter(
            order_status="DELIVERED",
            invoice_number__isnull=False,
            delivery__delivery_status="DELIVERED",
            delivery__buyer_confirmation="ACCEPTED",
        ).exclude(invoice_number=""),
        organization=request.buyer_organization,
        order_id=order_id,
    )
    latest_payment = order.payments.order_by("-payment_id").first()
    return render(request, "buyer/invoice.html", {
        "order": order,
        "delivery": order.delivery,
        "payment": latest_payment,
        "invoice_date": order.delivery.inspected_at or order.delivery.delivery_date or order.order_date,
    })


@buyer_required
@require_http_methods(["GET", "POST"])
def buyer_order_payment(request, order_id):
    order = buyer_object_404(
        BuyerOrder.objects.select_related("organization"),
        organization=request.buyer_organization,
        order_id=order_id,
    )
    form = BuyerPaymentSubmissionForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        result = submit_buyer_payment(
            order.pk,
            request.user.pk,
            form.cleaned_data["payment_method"],
            form.cleaned_data["transaction_reference"],
            form.cleaned_data["payment_proof"],
        )
        if result.outcome == BUYER_PAYMENT_RECORDED:
            messages.success(request, "Payment details were submitted for verification.")
            return redirect("buyer-order-detail", order_id=order.pk)
        messages.error(request, "Payment could not be submitted. Check the order status and existing payment history.")
    active_payment = order.payments.filter(payment_status__in=("PENDING", "PAID")).first()
    return render(request, "buyer/payment_submit.html", {
        "order": order,
        "form": form,
        "payments": order.payments.order_by("-payment_id"),
        "active_payment": active_payment,
    })


def _authorized_payment_admin(user):
    return (user.is_authenticated and user.is_staff and user.status == "ACTIVE"
            and user.role == "ADMIN" and user.has_perm("orders.verify_buyer_payment"))


def admin_buyer_payment_queue(request):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("admin:login"))
    if not _authorized_payment_admin(request.user):
        return HttpResponseForbidden("You are not authorized to verify buyer payments.")
    if request.method != "GET":
        return HttpResponseForbidden("Invalid request method.")
    payments = BuyerPayment.objects.filter(payment_status="PENDING").select_related("order", "organization", "paid_by").order_by("payment_id")
    context = {**admin.site.each_context(request), "payments": payments, "opts": BuyerPayment._meta}
    return render(request, "admin/orders/buyerpayment/pending_queue.html", context)


def admin_verify_buyer_payment(request, payment_id):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("admin:login"))
    if not _authorized_payment_admin(request.user):
        return HttpResponseForbidden("You are not authorized to verify buyer payments.")
    payment = get_object_or_404(BuyerPayment.objects.select_related("order", "organization", "paid_by", "verified_by"), pk=payment_id)
    if request.method == "POST":
        outcome = request.POST.get("outcome")
        result = verify_buyer_payment(payment.pk, request.user.pk, outcome)
        if result.outcome in (BUYER_PAYMENT_VERIFIED_PAID, BUYER_PAYMENT_VERIFIED_FAILED):
            messages.success(request, f"Payment #{payment.pk} marked {outcome.lower()}.")
        else:
            messages.warning(request, "This payment is already verified or the requested action is invalid.")
        return redirect("admin-buyer-payment-queue")
    if request.method != "GET":
        return HttpResponseForbidden("Invalid request method.")
    context = {**admin.site.each_context(request), "payment": payment, "opts": BuyerPayment._meta}
    return render(request, "admin/orders/buyerpayment/verify.html", context)


def admin_delivery_queue(request):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("admin:login"))
    if not _admin_can_assign(request.user):
        return HttpResponseForbidden("You are not authorized to assign delivery drivers.")
    orders = BuyerOrder.objects.filter(order_status="APPROVED").select_related("organization", "rate", "rate__material")
    context = {**admin.site.each_context(request), "orders": orders, "opts": BuyerOrder._meta}
    return render(request, "admin/orders/delivery_queue.html", context)


def admin_assign_driver(request, order_id):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("admin:login"))
    if not _admin_can_assign(request.user):
        return HttpResponseForbidden("You are not authorized to assign delivery drivers.")
    order = get_object_or_404(BuyerOrder, pk=order_id)
    form = DriverAssignmentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        result = assign_order_driver(order.pk, request.user.pk, form.cleaned_data["driver"].pk)
        if result.outcome == DELIVERY_OK:
            messages.success(request, f"Driver assigned to order #{order.pk}.")
            return redirect("admin-delivery-queue")
        messages.error(request, "The order or selected driver is no longer eligible for assignment.")
    context = {**admin.site.each_context(request), "order": order, "form": form, "opts": BuyerOrder._meta}
    return render(request, "admin/orders/assign_driver.html", context)


def admin_buyer_rejected_delivery_queue(request):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("admin:login"))
    if not _admin_can_assign(request.user):
        return HttpResponseForbidden("You are not authorized to resolve rejected deliveries.")
    if request.method != "GET":
        return HttpResponseForbidden("Invalid request method.")
    deliveries = (Delivery.objects.filter(delivery_status="REJECTED", buyer_confirmation="REJECTED",
                                          events__event_type="BUYER_REJECTED")
                  .select_related("order", "order__organization", "order__rate", "order__rate__material", "driver")
                  .prefetch_related("order__payments", "order__inventory_allocations")
                  .distinct().order_by("delivery_id"))
    context = {**admin.site.each_context(request), "deliveries": deliveries, "opts": BuyerOrder._meta}
    return render(request, "admin/orders/rejected_delivery_queue.html", context)


def admin_resolve_buyer_rejected_delivery(request, order_id):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("admin:login"))
    if not _admin_can_assign(request.user):
        return HttpResponseForbidden("You are not authorized to resolve rejected deliveries.")
    delivery = get_object_or_404(Delivery.objects.select_related(
        "order", "order__organization", "order__rate", "order__rate__material", "driver"
    ).prefetch_related("order__payments", "order__inventory_allocations"), order_id=order_id,
        delivery_status="REJECTED", buyer_confirmation="REJECTED", events__event_type="BUYER_REJECTED").distinct()
    redispatch_form = BuyerRejectedRedispatchForm(request.POST or None, prefix="redispatch")
    return_form = BuyerRejectedReturnForm(request.POST or None, prefix="return")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "redispatch" and redispatch_form.is_valid():
            result = redispatch_buyer_rejected_delivery(
                delivery.order_id, request.user.pk, redispatch_form.cleaned_data["driver"].pk,
                redispatch_form.cleaned_data["admin_note"])
        elif action == "return" and return_form.is_valid():
            result = return_buyer_rejected_delivery(
                delivery.order_id, request.user.pk, return_form.cleaned_data["return_reason"],
                confirmed=return_form.cleaned_data["confirm_return"])
        else:
            return render(request, "admin/orders/resolve_rejected_delivery.html", {
                **admin.site.each_context(request), "delivery": delivery,
                "redispatch_form": redispatch_form, "return_form": return_form,
                "opts": BuyerOrder._meta,
            })
        if result.outcome == DELIVERY_OK:
            messages.success(request, f"Order #{delivery.order_id} was assigned for redispatch.")
        elif result.outcome == DELIVERY_RETURNED_CANCELLED:
            messages.success(request, f"Order #{delivery.order_id} was cancelled after confirmed return.")
        elif result.outcome == DELIVERY_UNAUTHORIZED:
            return HttpResponseForbidden("You are not authorized to resolve rejected deliveries.")
        else:
            messages.error(request, "The resolution is invalid or this delivery is no longer eligible.")
        return redirect("admin-buyer-rejected-delivery-queue")
    if request.method != "GET":
        return HttpResponseForbidden("Invalid request method.")
    context = {**admin.site.each_context(request), "delivery": delivery,
               "redispatch_form": redispatch_form, "return_form": return_form, "opts": BuyerOrder._meta}
    return render(request, "admin/orders/resolve_rejected_delivery.html", context)


def driver_delivery_list(request):
    if not _active_driver(request.user):
        return HttpResponseForbidden("Only active drivers can access deliveries.")
    deliveries = Delivery.objects.filter(driver=request.user).select_related("order", "order__organization", "order__rate", "order__rate__material").order_by("-delivery_id")
    return render(request, "driver/delivery_list.html", {"deliveries": deliveries})


def driver_delivery_detail(request, order_id):
    if not _active_driver(request.user):
        return HttpResponseForbidden("Only active drivers can access deliveries.")
    delivery = get_object_or_404(Delivery.objects.select_related("order", "order__rate", "order__rate__material", "order__organization"), order_id=order_id, driver=request.user)
    decision_form = DeliveryRejectionForm(request.POST or None)
    submission_form = DeliverySubmissionForm(request.POST or None, request.FILES or None)
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("accept", "reject"):
            if action == "reject" and not decision_form.is_valid():
                return render(request, "driver/delivery_detail.html", {"delivery": delivery, "decision_form": decision_form, "submission_form": submission_form})
            result = driver_assignment_decision(order_id, request.user.pk, accept=action == "accept", reason=decision_form.cleaned_data.get("rejection_reason", ""))
        elif action == "submit" and submission_form.is_valid():
            result = submit_delivery(order_id, request.user.pk, submission_form.cleaned_data["delivered_quantity"], submission_form.cleaned_data["delivery_photo"])
        else:
            messages.error(request, "Correct the form errors and try again.")
            return render(request, "driver/delivery_detail.html", {"delivery": delivery, "decision_form": decision_form, "submission_form": submission_form})
        if result.outcome == DELIVERY_OK:
            messages.success(request, "Delivery status updated.")
        else:
            messages.error(request, "This delivery action is no longer valid.")
        return redirect("driver-delivery-detail", order_id=order_id)
    return render(request, "driver/delivery_detail.html", {"delivery": delivery, "decision_form": decision_form, "submission_form": submission_form})


@buyer_required
def buyer_delivery_list(request):
    deliveries = Delivery.objects.filter(order__organization=request.buyer_organization).select_related("order", "driver").order_by("-delivery_id")
    return render(request, "buyer/delivery_list.html", {"deliveries": deliveries})


@buyer_required
def buyer_delivery_detail(request, order_id):
    delivery = get_object_or_404(
        Delivery.objects.select_related("order", "order__rate", "order__rate__material", "driver", "inspected_by"),
        order__organization=request.buyer_organization,
        order_id=order_id,
    )
    rejection_form = BuyerInspectionRejectionForm(request.POST or None)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "reject" and not rejection_form.is_valid():
            return render(request, "buyer/delivery_detail.html", {"delivery": delivery, "rejection_form": rejection_form})
        if action not in ("accept", "reject"):
            return HttpResponseForbidden("Invalid delivery action.")
        reason = rejection_form.cleaned_data.get("rejection_reason", "") if action == "reject" else ""
        result = inspect_delivery(order_id, request.user.pk, accept=action == "accept", reason=reason)
        if result.outcome == DELIVERY_OK:
            messages.success(request, "Delivery inspection recorded.")
        else:
            messages.error(request, "This delivery cannot be inspected in its current state.")
        return redirect("buyer-delivery-detail", order_id=order_id)
    return render(request, "buyer/delivery_detail.html", {"delivery": delivery, "rejection_form": rejection_form})
