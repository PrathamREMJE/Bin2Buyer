from django.contrib import admin, messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.conf import settings
from django.shortcuts import get_object_or_404, redirect, render
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST
from django.db.models import Exists, OuterRef, Prefetch, Q

from accounts.permissions import buyer_object_404, buyer_required, get_active_buyer_context
from .forms import (BuyerOrderForm, DriverAssignmentForm, DeliveryRejectionForm,
                    DeliverySubmissionForm, BuyerInspectionRejectionForm,
                    BuyerPaymentSubmissionForm, DriverBuyerPaymentVerificationForm,
                    BuyerPaymentIssueForm, BuyerRejectedRedispatchForm,
                    BuyerRejectedReturnForm)
from .models import BuyerOrder, Delivery, BuyerPayment
from .razorpay import (
    RZP_DUPLICATE, RZP_FAILED, RZP_INVALID, RZP_PAID, RZP_PENDING,
    RZP_READY, RZP_STALE, RZP_UNAUTHORIZED, RZP_UNAVAILABLE,
    create_razorpay_order, process_razorpay_webhook,
    fetch_captured_payment_for_order, razorpay_is_configured, razorpay_webhook_is_configured,
    verify_checkout_payment, verify_webhook_signature,
)
from .invoices import build_invoice_pdf
from .services import (create_pending_order, eligible_catalogue, assign_order_driver,
                       driver_assignment_decision, submit_delivery, inspect_delivery,
                       claim_buyer_delivery,
                       DELIVERY_OK, submit_buyer_payment, BUYER_PAYMENT_RECORDED,
                       verify_buyer_payment, BUYER_PAYMENT_VERIFIED_PAID,
                       BUYER_PAYMENT_VERIFIED_FAILED, redispatch_buyer_rejected_delivery,
                       return_buyer_rejected_delivery, DELIVERY_RETURNED_CANCELLED,
                       confirm_buyer_payment,
                       BUYER_PAYMENT_CONFIRMED,
                       BUYER_PAYMENT_DISPUTED, verify_buyer_payment_by_driver)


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


def _buyer_can_pay_online(order, delivery, has_paid_payment, active_payment):
    """Keep buyer payment eligibility consistent across order and delivery views."""
    return (
        not has_paid_payment
        and order.order_status == "DELIVERED"
        and delivery is not None
        and delivery.delivery_status == "DELIVERED"
        and delivery.buyer_confirmation == "ACCEPTED"
        and delivery.delivered_quantity is not None
        and order.total_amount is not None and order.total_amount > 0
        and (active_payment is None or active_payment.payment_method == "RAZORPAY")
        and razorpay_is_configured()
    )


@buyer_required
def buyer_catalogue(request):
    all_catalogue = eligible_catalogue()
    catalogue = list(all_catalogue)
    search = request.GET.get("q", "").strip()
    grade = request.GET.get("grade", "").strip()
    category = request.GET.get("category", "").strip()
    sort = request.GET.get("sort", "name").strip()
    if search:
        catalogue = [
            item for item in catalogue
            if search.lower() in item["rate"].material.material_name.lower()
            or search.lower() in item["rate"].material.category.lower()
            or search.lower() in item["rate"].quality_grade.lower()
            or search.lower() in item["rate"].material.description.lower()
            or search.lower() in item["rate"].quality_criteria.lower()
        ]
    if grade:
        catalogue = [item for item in catalogue if item["rate"].quality_grade == grade]
    if category:
        catalogue = [
            item for item in catalogue
            if item["rate"].material.category == category
        ]
    sorters = {
        "name": lambda item: (item["rate"].material.material_name.lower(), item["rate"].quality_grade),
        "rate_low": lambda item: (item["rate"].selling_rate, item["rate"].material.material_name.lower()),
        "rate_high": lambda item: (-item["rate"].selling_rate, item["rate"].material.material_name.lower()),
        "stock": lambda item: (-item["orderable_quantity"], item["rate"].material.material_name.lower()),
    }
    if sort not in sorters:
        sort = "name"
    catalogue.sort(key=sorters[sort])

    return render(
        request,
        "buyer/catalogue.html",
        {
            "catalogue": catalogue,
            "search": search,
            "grade": grade,
            "category": category,
            "sort": sort,
            "grades": sorted({item["rate"].quality_grade for item in all_catalogue}),
            "categories": sorted({
                item["rate"].material.category
                for item in all_catalogue
                if item["rate"].material.category
            }, key=str.casefold),
        },
    )


@buyer_required
def buyer_material_detail(request, rate_id):
    item = next(
        (candidate for candidate in eligible_catalogue()
         if candidate["rate"].rate_id == rate_id),
        None,
    )
    if item is None:
        raise Http404("Material rate not found.")
    return render(request, "buyer/material_detail.html", {
        "rate": item["rate"],
        "available_quantity": item["orderable_quantity"],
        "reserved_quantity": item["reserved_quantity"],
        "total_quantity": item["total_quantity"],
        "can_order": item["orderable_quantity"] > 0,
    })


@buyer_required
def buyer_order_list(request):
    active_payments = BuyerPayment.objects.filter(
        order_id=OuterRef("pk"),
        payment_status__in=("PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED"),
    )
    orders = (
        BuyerOrder.objects.filter(organization=request.buyer_organization)
        .select_related("rate", "rate__material", "requested_by", "delivery")
        .prefetch_related(Prefetch(
            "payments",
            queryset=BuyerPayment.objects.order_by("-payment_id"),
            to_attr="order_history_payments",
        ))
        .annotate(has_paid_payment=Exists(
            BuyerPayment.objects.filter(order_id=OuterRef("pk"), payment_status="PAID")
        ))
        .annotate(
            has_active_payment=Exists(active_payments),
            has_active_razorpay_payment=Exists(active_payments.filter(payment_method="RAZORPAY")),
        )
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
            "razorpay_checkout_available": razorpay_is_configured(),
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
                direct_to_drivers=True,
            )
            if error:
                form.add_error("requested_quantity", error)
            else:
                messages.success(request, f"Order #{order.order_id} was reserved and is available to drivers.")
                return redirect("buyer-order-detail", order_id=order.order_id)
    else:
        initial = {}
        rate_id = request.GET.get("rate", "").strip()
        if rate_id.isdigit():
            initial["rate"] = int(rate_id)
        form = BuyerOrderForm(initial=initial)
    catalogue_options = [
        {
            "id": rate.rate_id,
            "material": rate.material.material_name,
            "grade": rate.quality_grade,
            "rate": str(rate.selling_rate),
            "available": str(form.orderable_by_rate.get(rate.rate_id, 0)),
        }
        for rate in form.fields["rate"].queryset
    ]
    selected_rate_id = form["rate"].value()
    try:
        selected_available_quantity = form.orderable_by_rate.get(int(selected_rate_id))
    except (TypeError, ValueError):
        selected_available_quantity = None
    return render(request, "buyer/order_create.html", {
        "form": form, "catalogue_options": catalogue_options,
        "selected_available_quantity": selected_available_quantity,
    })


@buyer_required
def buyer_order_detail(request, order_id):
    order = buyer_object_404(
        BuyerOrder.objects.select_related("rate", "rate__material", "requested_by", "assigned_driver"),
        organization=request.buyer_organization,
        order_id=order_id,
    )
    payments = order.payments.order_by("-payment_id")
    has_paid_payment = payments.filter(payment_status="PAID").exists()
    active_payment = payments.filter(payment_status__in=(
        "PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED",
    )).first()
    delivery = Delivery.objects.filter(order=order).first()
    can_pay_online = _buyer_can_pay_online(order, delivery, has_paid_payment, active_payment)
    return render(request, "buyer/order_detail.html", {
        "order": order, "payments": payments, "has_paid_payment": has_paid_payment,
        "can_pay_online": can_pay_online,
    })


def _get_invoice_order(request, order_id):
    if (request.user.is_staff and request.user.role == "ADMIN"
            and request.user.status == "ACTIVE"):
        if not request.user.has_perm("orders.view_buyerorder"):
            return None, HttpResponseForbidden("You do not have permission to view buyer invoices.")
        orders = BuyerOrder.objects.all()
    else:
        organization = get_active_buyer_context(request.user)
        if organization is None:
            return None, HttpResponseForbidden("You do not have access to buyer invoices.")
        orders = BuyerOrder.objects.filter(organization=organization)
    order = get_object_or_404(
        orders.select_related(
            "organization", "rate", "rate__material", "delivery", "delivery__inspected_by", "delivery__driver"
        ).filter(
            order_status="DELIVERED",
            invoice_number__isnull=False,
            payments__payment_status="PAID",
            delivery__delivery_status="DELIVERED",
            delivery__buyer_confirmation="ACCEPTED",
        ).exclude(invoice_number="").distinct(),
        order_id=order_id,
    )
    latest_payment = order.payments.filter(payment_status="PAID").order_by("-payment_id").first()
    return (order, latest_payment), None


@login_required
def buyer_order_invoice(request, order_id):
    invoice_data, error = _get_invoice_order(request, order_id)
    if error:
        return error
    order, latest_payment = invoice_data
    return render(request, "buyer/invoice.html", {
        "order": order,
        "delivery": order.delivery,
        "payment": latest_payment,
        "invoice_date": latest_payment.payment_date,
    })


@login_required
def buyer_order_invoice_pdf(request, order_id):
    invoice_data, error = _get_invoice_order(request, order_id)
    if error:
        return error
    order, payment = invoice_data
    response = HttpResponse(build_invoice_pdf(order, payment, order.delivery), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="invoice-{order.invoice_number}.pdf"'
    return response


@buyer_required
@require_http_methods(["GET", "POST"])
def buyer_order_payment(request, order_id):
    order = buyer_object_404(
        BuyerOrder.objects.select_related("organization", "delivery"),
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
            messages.success(request, "Payment details were submitted. Your assigned driver must verify receipt before payment is marked paid.")
            return redirect("buyer-order-detail", order_id=order.pk)
        messages.error(request, "Payment could not be submitted. Check the order status and existing payment history.")
    active_payment = order.payments.filter(payment_status__in=(
        "PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED", "PAID",
    )).order_by("-payment_id").first()
    latest_payment = order.payments.order_by("-payment_id").first()
    has_paid_payment = order.payments.filter(payment_status="PAID").exists()
    delivery = Delivery.objects.filter(order=order).first()
    delivery_confirmed = (
        order.order_status == "DELIVERED"
        and delivery is not None
        and delivery.delivery_status == "DELIVERED"
        and delivery.buyer_confirmation == "ACCEPTED"
        and delivery.delivered_quantity is not None
        and order.total_amount is not None
        and order.total_amount > 0
    )
    can_pay_online = _buyer_can_pay_online(order, delivery, has_paid_payment, active_payment)
    return render(request, "buyer/payment_submit.html", {
        "order": order,
        "form": form,
        "payments": order.payments.order_by("-payment_id"),
        "active_payment": active_payment,
        "latest_payment": latest_payment,
        "can_submit_payment": order.order_status == "DELIVERED" and active_payment is None,
        "can_pay_online": can_pay_online,
        "razorpay_key_id": settings.RAZORPAY_KEY_ID if can_pay_online else "",
    })


@buyer_required
@require_POST
def buyer_razorpay_order(request, order_id):
    result = create_razorpay_order(order_id, request.user.pk)
    if result.outcome == RZP_READY:
        return JsonResponse({
            "status": "ready",
            "payment_id": result.payment_id,
            "key_id": settings.RAZORPAY_KEY_ID,
            "order_id": result.gateway_order_id,
            "amount": result.amount_paise,
            "currency": "INR",
            "name": request.user.name,
            "email": request.user.email,
            "contact": request.user.phone or "",
            "verify_url": reverse(
                "buyer-razorpay-verify",
                args=(order_id, result.payment_id),
            ),
            "invoice_url": reverse("buyer-order-invoice", args=(order_id,)),
            "order_detail_url": reverse("buyer-order-detail", args=(order_id,)),
        })
    if result.outcome == RZP_PAID:
        return JsonResponse({"status": "paid", "detail": "This order has already been paid."}, status=409)
    if result.outcome == RZP_UNAUTHORIZED:
        return JsonResponse({"status": "error", "detail": "You cannot pay for this order."}, status=403)
    if result.outcome == RZP_UNAVAILABLE:
        return JsonResponse({
            "status": "error",
            "detail": "Online payment is unavailable. You can use the manual payment option.",
        }, status=503)
    return JsonResponse({
        "status": "error",
        "detail": "Payment is unavailable in the current order or payment state.",
    }, status=409)


@buyer_required
@require_POST
def buyer_razorpay_verify(request, order_id, payment_id):
    payment = get_object_or_404(
        BuyerPayment,
        pk=payment_id,
        order_id=order_id,
        organization=request.buyer_organization,
    )
    result = verify_checkout_payment(
        payment.pk,
        request.user.pk,
        request.POST.get("razorpay_order_id", ""),
        request.POST.get("razorpay_payment_id", ""),
        request.POST.get("razorpay_signature", ""),
    )
    if result.outcome == RZP_PAID:
        return JsonResponse({
            "status": "paid",
            "invoice_url": reverse("buyer-order-invoice", args=(order_id,)),
        })
    if result.outcome == RZP_PENDING:
        return JsonResponse({
            "status": "pending",
            "detail": "Razorpay is confirming payment capture. Refresh this page shortly.",
        }, status=202)
    if result.outcome == RZP_FAILED:
        return JsonResponse({
            "status": "failed",
            "detail": "Razorpay reported that payment failed. You can retry from this page.",
        }, status=402)
    if result.outcome == RZP_UNAVAILABLE:
        return JsonResponse({
            "status": "pending",
            "detail": "Payment status could not be confirmed. Check this page again shortly.",
        }, status=503)
    if result.outcome == RZP_UNAUTHORIZED:
        return JsonResponse({"status": "error", "detail": "You cannot verify this payment."}, status=403)
    return JsonResponse({
        "status": "error",
        "detail": "Payment verification failed. The order has not been marked paid.",
    }, status=400)


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    signature = request.headers.get("X-Razorpay-Signature", "")
    event_id = request.headers.get("X-Razorpay-Event-Id", "")
    if not razorpay_webhook_is_configured():
        return JsonResponse({"status": "unavailable"}, status=503)
    if not event_id or len(event_id) > 100 or not verify_webhook_signature(request.body, signature):
        return JsonResponse({"status": "invalid_signature"}, status=400)
    try:
        import json
        payload = json.loads(request.body)
    except (UnicodeDecodeError, ValueError, TypeError):
        return JsonResponse({"status": "invalid_payload"}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"status": "invalid_payload"}, status=400)
    event_type = payload.get("event")
    event_payload = payload.get("payload")
    payment_payload = event_payload.get("payment") if isinstance(event_payload, dict) else None
    payment_entity = payment_payload.get("entity") if isinstance(payment_payload, dict) else None
    if event_type == "order.paid" and not payment_entity and isinstance(event_payload, dict):
        order_payload = event_payload.get("order")
        order_entity = order_payload.get("entity") if isinstance(order_payload, dict) else None
        gateway_order_id = order_entity.get("id") if isinstance(order_entity, dict) else None
        if not isinstance(gateway_order_id, str) or not gateway_order_id:
            return JsonResponse({"status": "invalid_payload"}, status=400)
        try:
            payment_entity = fetch_captured_payment_for_order(gateway_order_id)
        except Exception:
            return JsonResponse({"status": "temporarily_unavailable"}, status=503)
        if payment_entity is None:
            return JsonResponse({"status": "awaiting_capture"}, status=202)
    if not isinstance(payment_entity, dict) or not payment_entity:
        return JsonResponse({"status": "invalid_payload"}, status=400)
    result = process_razorpay_webhook(event_id, event_type, payment_entity)
    if result.outcome in (RZP_PAID, RZP_FAILED, RZP_PENDING, RZP_DUPLICATE, RZP_STALE):
        return JsonResponse({"status": result.outcome})
    return JsonResponse({"status": "ignored"})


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
    # Buyer-to-driver payments are verified in the assigned driver's queue.
    payments = BuyerPayment.objects.none()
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
    orders = BuyerOrder.objects.filter(
        order_status__in=("APPROVED", "READY_FOR_DRIVER"), assigned_driver__isnull=True,
    ).select_related("organization", "rate", "rate__material")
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
    available_orders = (
        BuyerOrder.objects.filter(order_status="READY_FOR_DRIVER", assigned_driver__isnull=True)
        .exclude(delivery__events__actor=request.user, delivery__events__event_type="DRIVER_REJECTED")
        .select_related("organization", "requested_by", "rate", "rate__material")
        .order_by("order_date")
    )
    return render(request, "driver/delivery_list.html", {
        "deliveries": deliveries,
        "available_orders": available_orders,
    })


@require_http_methods(["GET"])
def driver_available_delivery_list(request):
    if not _active_driver(request.user):
        return HttpResponseForbidden("Only active drivers can access available deliveries.")
    orders = (BuyerOrder.objects.filter(order_status="READY_FOR_DRIVER", assigned_driver__isnull=True)
              .exclude(delivery__events__actor=request.user, delivery__events__event_type="DRIVER_REJECTED")
              .select_related("organization", "requested_by", "rate", "rate__material")
              .order_by("order_date"))
    return render(request, "driver/available_delivery_list.html", {"orders": orders})


@require_http_methods(["POST"])
def driver_claim_buyer_delivery(request, order_id):
    if not _active_driver(request.user):
        return HttpResponseForbidden("Only active drivers can claim buyer deliveries.")
    result = claim_buyer_delivery(order_id, request.user.pk)
    if result.outcome == DELIVERY_OK:
        messages.success(request, f"Order #{order_id} is assigned to you. Review it and accept or reject the assignment.")
        return redirect("driver-delivery-detail", order_id=order_id)
    messages.error(request, "This delivery is no longer available or its inventory reservation is invalid.")
    return redirect("driver-available-delivery-list")


@require_http_methods(["GET", "POST"])
def driver_delivery_detail(request, order_id):
    if not _active_driver(request.user):
        return HttpResponseForbidden("Only active drivers can access deliveries.")
    delivery = get_object_or_404(
        Delivery.objects.select_related(
            "order", "order__rate", "order__rate__material", "order__organization",
            "order__requested_by", "driver",
        ),
        order_id=order_id,
        driver=request.user,
    )
    decision_form = DeliveryRejectionForm(
        request.POST if request.method == "POST" and request.POST.get("action") == "reject" else None
    )
    submission_form = DeliverySubmissionForm(request.POST or None, request.FILES or None)
    def page_context():
        active_allocations = delivery.order.inventory_allocations.filter(status="ALLOCATED")
        reserved_quantity = sum(
            (allocation.fulfilled_quantity or allocation.allocated_quantity
             for allocation in active_allocations),
            0,
        )
        return {
            "delivery": delivery,
            "decision_form": decision_form,
            "submission_form": submission_form,
            "reserved_quantity": reserved_quantity,
            "payment": delivery.order.payments.order_by("-payment_id").first(),
        }

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "accept":
            result = driver_assignment_decision(order_id, request.user.pk, accept=True)
            success_message = "Delivery accepted. You can now record the delivered material."
        elif action == "reject":
            if not decision_form.is_valid():
                return render(request, "driver/delivery_detail.html", page_context())
            result = driver_assignment_decision(
                order_id, request.user.pk, accept=False,
                reason=decision_form.cleaned_data["rejection_reason"],
            )
            success_message = "Assignment rejected and returned to the available driver queue."
        elif action == "submit":
            if not submission_form.is_valid():
                return render(request, "driver/delivery_detail.html", page_context())
            result = submit_delivery(
                order_id, request.user.pk,
                submission_form.cleaned_data["delivered_quantity"],
            )
            success_message = "Delivery marked complete and sent to the buyer for receipt confirmation."
        else:
            return HttpResponseForbidden("Invalid delivery action.")
        if result.outcome == DELIVERY_OK:
            messages.success(request, success_message)
        else:
            messages.error(request, "This action is no longer valid for the current delivery status.")
        return redirect("driver-delivery-detail", order_id=order_id)
    return render(request, "driver/delivery_detail.html", page_context())


@require_http_methods(["GET"])
def driver_buyer_payment_receipt(request, payment_id):
    if not _active_driver(request.user):
        return HttpResponseForbidden("Only active drivers can access buyer payment receipts.")
        payment = get_object_or_404(
        BuyerPayment.objects.select_related(
            "order", "order__rate", "order__rate__material", "organization", "paid_by", "collected_by",
        ),
        pk=payment_id,
        collected_by=request.user,
    )
    return render(request, "driver/buyer_payment_receipt.html", {"payment": payment})


@require_http_methods(["GET", "POST"])
def driver_buyer_payment_verification(request, payment_id):
    if not _active_driver(request.user):
        return HttpResponseForbidden("Only active drivers can verify buyer payments.")
    payment = get_object_or_404(
        BuyerPayment.objects.select_related(
            "order", "order__rate", "order__rate__material", "organization", "paid_by", "collected_by",
        ).filter(
            Q(collected_by=request.user) | Q(collected_by__isnull=True),
            order__assigned_driver=request.user,
        ).exclude(payment_method="RAZORPAY"),
        pk=payment_id,
    )
    form = DriverBuyerPaymentVerificationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        result = verify_buyer_payment_by_driver(
            payment.pk,
            request.user.pk,
            form.cleaned_data["outcome"],
            form.cleaned_data["reason"],
        )
        if result.outcome == BUYER_PAYMENT_VERIFIED_PAID:
            messages.success(request, "Payment receipt verified. The buyer invoice is now available.")
        elif result.outcome == BUYER_PAYMENT_VERIFIED_FAILED:
            messages.warning(request, "Payment was rejected and the buyer was notified.")
        else:
            messages.error(request, "This payment is no longer eligible for verification.")
        return redirect("driver-buyer-payment-verification", payment_id=payment.pk)
    return render(request, "driver/buyer_payment_verification.html", {
        "payment": payment,
        "form": form,
    })


@buyer_required
def buyer_delivery_list(request):
    deliveries = list(
        Delivery.objects.filter(order__organization=request.buyer_organization)
        .select_related("order", "order__rate", "order__rate__material", "driver")
        .prefetch_related(
            Prefetch(
                "order__payments",
                queryset=BuyerPayment.objects.order_by("-payment_id"),
                to_attr="delivery_payment_attempts",
            )
        )
        .order_by("-delivery_id")
    )
    active_statuses = {"PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED"}
    for delivery in deliveries:
        attempts = delivery.order.delivery_payment_attempts
        paid_payment = next((p for p in attempts if p.payment_status == "PAID"), None)
        active_payment = next((p for p in attempts if p.payment_status in active_statuses), None)
        latest_payment = attempts[0] if attempts else None
        delivery.can_start_payment = (
            active_payment is None
            and _buyer_can_pay_online(delivery.order, delivery, paid_payment is not None, None)
        )
        if paid_payment:
            delivery.payment_label = "Payment Completed"
            delivery.payment_state = "paid"
        elif active_payment:
            delivery.payment_label = active_payment.get_payment_status_display()
            delivery.payment_state = active_payment.payment_status.lower()
        elif latest_payment and latest_payment.payment_status == "FAILED":
            delivery.payment_label = latest_payment.get_payment_status_display()
            delivery.payment_state = "failed"
        elif delivery.can_start_payment:
            delivery.payment_label = "Payment due"
            delivery.payment_state = "due"
        elif delivery.delivery_status != "DELIVERED":
            delivery.payment_label = "Awaiting delivery"
            delivery.payment_state = "pending"
        elif delivery.buyer_confirmation != "ACCEPTED":
            delivery.payment_label = "Awaiting buyer confirmation"
            delivery.payment_state = "pending"
        else:
            delivery.payment_label = "Payment unavailable"
            delivery.payment_state = "pending"
    return render(request, "buyer/delivery_list.html", {"deliveries": deliveries})


@buyer_required
@require_http_methods(["GET", "POST"])
def buyer_delivery_detail(request, order_id):
    delivery = get_object_or_404(
        Delivery.objects.select_related("order", "order__rate", "order__rate__material", "driver", "inspected_by"),
        order__organization=request.buyer_organization,
        order_id=order_id,
    )
    rejection_form = BuyerInspectionRejectionForm(request.POST or None)
    payment_issue_form = BuyerPaymentIssueForm(request.POST or None)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "reject" and not rejection_form.is_valid():
            return render(request, "buyer/delivery_detail.html", {"delivery": delivery, "rejection_form": rejection_form})
        if action not in ("accept", "reject"):
            if action != "report-payment-issue":
                return HttpResponseForbidden("Invalid delivery action.")
            payment = get_object_or_404(
                BuyerPayment, pk=request.POST.get("payment_id"), order=delivery.order,
            )
            if action == "report-payment-issue" and not payment_issue_form.is_valid():
                return render(request, "buyer/delivery_detail.html", {
                    "delivery": delivery, "rejection_form": rejection_form,
                    "payment_issue_form": payment_issue_form, "payment": payment,
                })
            result = confirm_buyer_payment(
                payment.pk, request.user.pk, accept=False,
                reason=payment_issue_form.cleaned_data.get("reason", ""),
            )
            if result.outcome == BUYER_PAYMENT_CONFIRMED:
                messages.success(request, "Payment receipt confirmed. Your invoice is now available.")
            elif result.outcome == BUYER_PAYMENT_DISPUTED:
                messages.warning(request, "Payment issue reported for review.")
            else:
                messages.error(request, "This payment cannot be updated in its current state.")
            return redirect("buyer-delivery-detail", order_id=order_id)
        reason = rejection_form.cleaned_data.get("rejection_reason", "") if action == "reject" else ""
        result = inspect_delivery(order_id, request.user.pk, accept=action == "accept", reason=reason)
        if result.outcome == DELIVERY_OK:
            messages.success(request, "Delivery inspection recorded.")
        else:
            messages.error(request, "This delivery cannot be inspected in its current state.")
        return redirect("buyer-delivery-detail", order_id=order_id)
    payment = delivery.order.payments.order_by("-payment_id").first()
    return render(request, "buyer/delivery_detail.html", {
        "delivery": delivery, "rejection_form": rejection_form,
        "payment_issue_form": payment_issue_form, "payment": payment,
    })
