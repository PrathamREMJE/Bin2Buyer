from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.http import Http404, HttpResponseForbidden
from django.views.decorators.http import require_http_methods

from accounts.permissions import buyer_object_404, buyer_required
from .forms import (BuyerOrderForm, DriverAssignmentForm, DeliveryRejectionForm,
                    DeliverySubmissionForm, BuyerInspectionRejectionForm)
from .models import BuyerOrder, Delivery
from .services import (create_pending_order, eligible_catalogue, assign_order_driver,
                       driver_assignment_decision, submit_delivery, inspect_delivery,
                       DELIVERY_OK)


def _admin_can_assign(user):
    return (user.is_authenticated and user.is_staff and user.status == "ACTIVE"
            and user.role == "ADMIN" and user.has_perm("orders.assign_buyer_order_driver"))


def _active_driver(user):
    return user.is_authenticated and user.status == "ACTIVE" and user.role == "DRIVER"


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
    return render(request, "buyer/order_detail.html", {"order": order})


def admin_delivery_queue(request):
    if not request.user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    if not _admin_can_assign(request.user):
        return HttpResponseForbidden("You are not authorized to assign delivery drivers.")
    orders = BuyerOrder.objects.filter(order_status="APPROVED").select_related("organization", "rate", "rate__material")
    return render(request, "admin/orders/delivery_queue.html", {"orders": orders})


def admin_assign_driver(request, order_id):
    if not request.user.is_authenticated or not _admin_can_assign(request.user):
        return HttpResponseForbidden("You are not authorized to assign delivery drivers.")
    order = get_object_or_404(BuyerOrder, pk=order_id)
    form = DriverAssignmentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        result = assign_order_driver(order.pk, request.user.pk, form.cleaned_data["driver"].pk)
        if result.outcome == DELIVERY_OK:
            messages.success(request, f"Driver assigned to order #{order.pk}.")
            return redirect("admin-delivery-queue")
        messages.error(request, "The order or selected driver is no longer eligible for assignment.")
    return render(request, "admin/orders/assign_driver.html", {"order": order, "form": form})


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
    delivery = buyer_object_404(Delivery.objects.select_related("order", "order__rate", "order__rate__material", "driver", "inspected_by"), organization=request.buyer_organization, order_id=order_id)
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
