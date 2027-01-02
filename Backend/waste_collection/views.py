import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.utils.dateparse import parse_date
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from accounts.permissions import seller_required
from materials.models import Material, MaterialRate
from orders.models import BuyerOrder, BuyerPayment

from .forms import (
    InspectionForm, PickupRequestForm, SellerPaymentDisputeForm,
    SellerPaymentForm, WastePhotoForm,
)
from .models import Collection, PickupRequest, SellerPayment
from .services import (
    OFFER_AMBIGUOUS_RATE,
    OFFER_AMOUNT_OVERFLOW,
    OFFER_GENERATED,
    OFFER_INVALID_RATE,
    OFFER_MISSING_RATE,
    OFFER_REJECTED_GRADE,
    OFFER_DECISION_ACCEPTED,
    OFFER_DECISION_DECLINED,
    OFFER_DECISION_NOT_FOUND,
    OFFER_DECISION_STALE,
    COLLECTION_CONFIRMATION_CONFIRMED,
    confirm_physical_collection,
    _has_valid_offer_snapshots,
    decide_seller_offer,
    generate_seller_offer,
    record_seller_payment,
    SELLER_PAYMENT_RECORDED,
    SELLER_PAYMENT_NOT_FOUND,
    SELLER_PAYMENT_DUPLICATE,
    SELLER_PAYMENT_STALE,
    accept_pickup_request,
    confirm_seller_payment_received,
    SELLER_PAYMENT_VERIFY_INVENTORY_FAILED,
    dispute_seller_payment,
    PICKUP_ASSIGNMENT_OK,
    PICKUP_ASSIGNMENT_DUPLICATE,
)
logger = logging.getLogger(__name__)


def _seller_only(request):
    return (
        not request.user.is_staff
        and request.user.role == "SELLER"
        and request.user.status == "ACTIVE"
    )


@login_required
@require_http_methods(["GET", "POST"])
def seller_pickup_create(request):
    if not _seller_only(request):
        return HttpResponseForbidden("You do not have access to Seller Pickup Requests.")

    form = PickupRequestForm(request.POST or None, request.FILES or None)
    if request.method == "POST":
        if form.is_valid():
            pickup = form.save(commit=False)
            pickup.seller = request.user
            pickup.save()
            messages.success(request, f"Pickup request #{pickup.request_id} was created.")
            return redirect("seller_pickup_detail", request_id=pickup.request_id)
        messages.error(request, "Please correct the errors below and submit the request again.")

    return render(request, "seller/pickup_request_form.html", {"form": form})


@login_required
@require_http_methods(["GET"])
def seller_pickup_list(request):
    if not _seller_only(request):
        return HttpResponseForbidden("You do not have access to Seller Pickup Requests.")

    pickups = PickupRequest.objects.filter(seller=request.user).select_related(
        "material", "assigned_driver"
    ).order_by("-created_at")
    return render(request, "seller/pickup_request_list.html", {"pickup_requests": pickups})


@login_required
@require_http_methods(["GET"])
def seller_pickup_detail(request, request_id):
    if not _seller_only(request):
        return HttpResponseForbidden("You do not have access to Seller Pickup Requests.")

    pickup = get_object_or_404(
        PickupRequest.objects.select_related("material", "assigned_driver"),
        request_id=request_id,
        seller=request.user,
    )
    collection = getattr(pickup, "collection", None)
    seller_payment = (
        SellerPayment.objects.filter(
            collection=collection,
            seller=request.user,
            collection__request__seller=request.user,
        ).first()
        if collection
        else None
    )
    can_decide_offer = bool(
        collection
        and pickup.request_status == "IN_PROGRESS"
        and collection.seller_offer_status == "PENDING"
        and collection.collection_status == "OFFER_PENDING"
        and _has_valid_offer_snapshots(collection, pickup)
    )
    offer_rate_issue = None
    if (
        collection
        and collection.collection_status == "INSPECTED"
        and collection.seller_offer_status == "PENDING"
        and collection.rate_id is None
    ):
        active_rates = MaterialRate.objects.filter(
            material_id=pickup.material_id,
            quality_grade=collection.quality_grade,
            status="ACTIVE",
        )
        active_rate_count = active_rates.count()
        if active_rate_count == 0:
            offer_rate_issue = "missing"
        elif active_rate_count > 1:
            offer_rate_issue = "ambiguous"
        else:
            rate = active_rates.only("purchase_rate").first()
            if (
                rate.purchase_rate is None
                or not rate.purchase_rate.is_finite()
                or rate.purchase_rate <= 0
            ):
                offer_rate_issue = "invalid"
    return render(
        request,
        "seller/pickup_request_detail.html",
        {
            "pickup": pickup,
            "collection": collection,
            "seller_payment": seller_payment,
            "can_decide_offer": can_decide_offer,
            "offer_rate_issue": offer_rate_issue,
        },
    )
@login_required
@require_POST
def seller_pickup_photo(request, request_id):
    if not _seller_only(request):
        return HttpResponseForbidden("You do not have access to Seller Pickup Requests.")

    pickup = get_object_or_404(PickupRequest, request_id=request_id, seller=request.user)
    form = WastePhotoForm(request.POST, request.FILES)

    if pickup.request_status != "PENDING" or pickup.assigned_driver_id is not None:
        messages.error(request, "The photo can no longer be changed.")
    elif form.is_valid():
        pickup.waste_photo = form.cleaned_data["waste_photo"]
        pickup.save(update_fields=["waste_photo"])
        messages.success(request, "Photo updated.")
    else:
        messages.error(request, "Choose a valid image up to 5 MB.")

    return redirect("seller_pickup_detail", request_id=request_id)

@seller_required
@require_http_methods(["GET"])
def seller_payment_history(request):
    payments = SellerPayment.objects.filter(
        seller=request.user,
        collection__request__seller=request.user,
    ).select_related(
        "collection__request",
        "collection__request__material",
        "collection__driver",
    )

    status_filter = request.GET.get("status", "")
    valid_statuses = {status for status, _label in SellerPayment.PAYMENT_STATUS_CHOICES}
    if status_filter in valid_statuses:
        payments = payments.filter(payment_status=status_filter)
    else:
        status_filter = ""

    paginator = Paginator(payments.order_by("-payment_id"), 10)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "seller/payment_history.html",
        {
            "page_obj": page_obj,
            "status_filter": status_filter,
            "payment_totals": {
                "received": SellerPayment.objects.filter(
                    seller=request.user,
                    collection__request__seller=request.user,
                    payment_status="PAID",
                ).aggregate(total=Sum("amount"))["total"] or 0,
                "awaiting": SellerPayment.objects.filter(
                    seller=request.user,
                    collection__request__seller=request.user,
                    payment_status="PENDING_SELLER_CONFIRMATION",
                ).aggregate(total=Sum("amount"))["total"] or 0,
                "disputed_count": SellerPayment.objects.filter(
                    seller=request.user,
                    collection__request__seller=request.user,
                    payment_status="DISPUTED",
                ).count(),
            },
        },
    )


@seller_required
@require_http_methods(["GET"])
def seller_payment_receipt(request, payment_id):
    payment = get_object_or_404(
        SellerPayment.objects.select_related(
            "seller",
            "collection__request__material",
            "collection__driver",
        ),
        payment_id=payment_id,
        seller=request.user,
        collection__request__seller=request.user,
        payment_status="PAID",
    )
    return render(
        request,
        "seller/payment_receipt.html",
        {
            "payment": payment,
            "receipt_number": f"B2B-SP-{payment.payment_id:08d}",
        },
    )


@seller_required
@require_POST
def seller_confirm_payment_received(request, payment_id):
    result = confirm_seller_payment_received(payment_id, request.user.pk)
    if result.outcome == "confirmed":
        messages.success(request, "Payment confirmed and collected material added to buyer inventory.")
    elif result.outcome == "not_found":
        return get_object_or_404(
            SellerPayment.objects.filter(seller=request.user), pk=payment_id
        )
    elif result.outcome == SELLER_PAYMENT_VERIFY_INVENTORY_FAILED:
        messages.error(
            request,
            "Payment confirmation could not finish because the collection could not be added to inventory. "
            "No payment confirmation was saved. Please try again or contact support.",
        )
    else:
        messages.error(request, "This payment is no longer awaiting your confirmation.")
    return redirect("seller-payment-history")


@seller_required
@require_POST
def seller_dispute_payment(request, payment_id):
    form = SellerPaymentDisputeForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please explain the payment problem before submitting a dispute.")
        return redirect("seller-payment-history")
    result = dispute_seller_payment(payment_id, request.user.pk, form.cleaned_data["reason"])
    if result.outcome == "disputed":
        messages.success(request, "Payment flagged for admin review. It has not been marked as received.")
    elif result.outcome == "not_found":
        return get_object_or_404(
            SellerPayment.objects.filter(seller=request.user), pk=payment_id
        )
    else:
        messages.error(request, "This payment is no longer awaiting confirmation.")
    return redirect("seller-payment-history")
@login_required
@require_POST
def seller_pickup_photo(request, request_id):
    if not _seller_only(request):
        return HttpResponseForbidden("You do not have access to Seller Pickup Requests.")

    pickup = get_object_or_404(PickupRequest, request_id=request_id, seller=request.user)
    form = WastePhotoForm(request.POST, request.FILES)

    if pickup.request_status != "PENDING":
        messages.error(request, "The photo can no longer be changed.")
    elif form.is_valid():
        pickup.waste_photo = form.cleaned_data["waste_photo"]
        pickup.save(update_fields=["waste_photo"])
        messages.success(request, "Photo updated.")
    else:
        messages.error(request, "Choose a valid image up to 5 MB.")

    return redirect("seller_pickup_detail", request_id=request_id)

@login_required
@require_POST
def seller_offer_accept(request, request_id):
    return _seller_offer_decision(request, request_id, "ACCEPTED")


@login_required
@require_POST
def seller_offer_decline(request, request_id):
    return _seller_offer_decision(request, request_id, "DECLINED")


def _seller_offer_decision(request, request_id, decision):
    if not _seller_only(request):
        return HttpResponseForbidden("You do not have access to Seller Pickup Requests.")

    result = decide_seller_offer(request_id, request.user.pk, decision)
    if result.outcome == OFFER_DECISION_NOT_FOUND:
        return get_object_or_404(PickupRequest, request_id=request_id, seller=request.user)

    if result.outcome == OFFER_DECISION_ACCEPTED:
        messages.success(request, f"Offer for pickup request #{request_id} accepted.")
    elif result.outcome == OFFER_DECISION_DECLINED:
        messages.success(request, f"Offer for pickup request #{request_id} declined.")
    elif result.outcome == OFFER_DECISION_STALE:
        messages.error(request, "This offer has already been decided or is no longer available.")
    else:
        messages.error(request, "This offer is incomplete or invalid and cannot be decided.")
    return redirect("seller_pickup_detail", request_id=request_id)


def _active_driver_only(request):
    return (
        request.user.is_authenticated
        and not request.user.is_staff
        and request.user.role == "DRIVER"
        and request.user.status == "ACTIVE"
    )


def _driver_forbidden(request):
    return HttpResponseForbidden("You do not have access to Driver Pickup Requests.")


def _driver_pickups_for_user(user):
    return PickupRequest.objects.filter(assigned_driver=user)


DRIVER_PICKUP_SORTS = {
    "id_asc": ("request_id",),
    "id_desc": ("-request_id",),
    "newest": ("-created_at", "-request_id"),
    "oldest": ("created_at", "request_id"),
    "quantity_asc": ("estimated_weight", "request_id"),
    "quantity_desc": ("-estimated_weight", "request_id"),
    "pickup_earliest": ("preferred_date", "preferred_time", "request_id"),
    "pickup_latest": ("-preferred_date", "-preferred_time", "-request_id"),
}


def _driver_pickup_list_context(request, pickups, *, available):
    """Apply validated list filters while keeping the caller's authorization scope."""
    params = request.GET
    material_options = Material.objects.filter(
        pickup_requests__in=pickups.values("pk")
    ).distinct().order_by("material_name")
    sort = params.get("sort", "pickup_earliest").strip()
    if sort not in DRIVER_PICKUP_SORTS:
        sort = "pickup_earliest"

    filter_errors = []
    status = params.get("status", "").strip()
    if not available:
        valid_statuses = {value for value, _label in PickupRequest.STATUS_CHOICES}
        if status not in valid_statuses:
            status = ""
        elif status:
            pickups = pickups.filter(request_status=status)
    else:
        status = ""

    material_id = params.get("material", "").strip()
    if material_id:
        if material_id.isdigit():
            pickups = pickups.filter(material_id=int(material_id))
        else:
            material_id = ""

    pickup_date = params.get("pickup_date", "").strip()
    if pickup_date:
        parsed_date = parse_date(pickup_date)
        if parsed_date:
            pickups = pickups.filter(preferred_date=parsed_date)
        else:
            filter_errors.append("Enter a valid pickup date.")

    quantity_values = {}
    for key, lookup, label in (
        ("min_quantity", "estimated_weight__gte", "Minimum quantity"),
        ("max_quantity", "estimated_weight__lte", "Maximum quantity"),
    ):
        value = params.get(key, "").strip()
        quantity_values[key] = value
        if not value:
            continue
        try:
            quantity = Decimal(value)
        except (InvalidOperation, ValueError):
            filter_errors.append(f"{label} must be a valid number.")
            continue
        if not quantity.is_finite() or quantity < 0:
            filter_errors.append(f"{label} must be zero or greater.")
            continue
        pickups = pickups.filter(**{lookup: quantity})

    min_quantity = quantity_values["min_quantity"]
    max_quantity = quantity_values["max_quantity"]
    try:
        if min_quantity and max_quantity and Decimal(min_quantity) > Decimal(max_quantity):
            filter_errors.append("Minimum quantity cannot exceed maximum quantity.")
            pickups = pickups.none()
    except (InvalidOperation, ValueError):
        pass

    location = params.get("location", "").strip()[:100]
    if location:
        pickups = pickups.filter(pickup_address__icontains=location)

    pickups = pickups.select_related("material").order_by(*DRIVER_PICKUP_SORTS[sort])
    sort_options = [
        ("id_asc", "Request ID: Low to High"),
        ("id_desc", "Request ID: High to Low"),
        ("newest", "Newest Assigned First" if not available else "Newest First"),
        ("oldest", "Oldest First"),
        ("quantity_asc", "Quantity: Low to High"),
        ("quantity_desc", "Quantity: High to Low"),
        ("pickup_earliest", "Pickup Date: Earliest First"),
        ("pickup_latest", "Pickup Date: Latest First"),
    ]
    filters_applied = any((status, material_id, pickup_date, min_quantity, max_quantity, location))
    return {
        "pickups": pickups,
        "sort": sort,
        "sort_options": sort_options,
        "materials": material_options,
        "selected_material": material_id,
        "selected_status": status,
        "pickup_date_filter": pickup_date,
        "min_quantity_filter": min_quantity,
        "max_quantity_filter": max_quantity,
        "location_filter": location,
        "status_choices": PickupRequest.STATUS_CHOICES if not available else (),
        "filters_applied": filters_applied,
        "filter_errors": filter_errors,
    }


@login_required
def driver_dashboard(request):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    mine = _driver_pickups_for_user(request.user)
    available = PickupRequest.objects.filter(
        request_status="PENDING", assigned_driver__isnull=True
    )
    available_buyer_deliveries = BuyerOrder.objects.filter(
        order_status="READY_FOR_DRIVER", assigned_driver__isnull=True,
    )
    context = {
        "available_count": available.count(),
        "available_buyer_deliveries_count": available_buyer_deliveries.count(),
        "available_buyer_deliveries": available_buyer_deliveries.select_related(
            "organization", "rate", "rate__material",
        ).order_by("order_date")[:5],
        "assigned_count": mine.filter(request_status__in=("PENDING", "ASSIGNED")).count(),
        "in_progress_count": mine.filter(request_status="IN_PROGRESS").count(),
        "completed_count": mine.filter(request_status="COMPLETED").count(),
        "inspected_count": Collection.objects.filter(driver=request.user, collection_status="INSPECTED").count(),
        "recent_pickups": mine.select_related("material").order_by("-created_at")[:5],
        "driver_buyer_payment_requests": BuyerPayment.objects.filter(
            Q(collected_by=request.user) | Q(collected_by__isnull=True, order__assigned_driver=request.user),
            order__assigned_driver=request.user,
            payment_status__in=("PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED"),
        ).exclude(payment_method="RAZORPAY").select_related(
            "order", "order__rate", "order__rate__material", "organization", "paid_by",
        ).order_by("submitted_at", "payment_id"),
        "driver_buyer_payment_history": BuyerPayment.objects.filter(
            collected_by=request.user,
            payment_status__in=("PAID", "FAILED"),
        ).select_related(
            "order", "order__rate", "order__rate__material", "organization", "paid_by",
        ).order_by("-verified_at", "-payment_id")[:5],
        "driver_buyer_payments_pending_count": BuyerPayment.objects.filter(
            Q(collected_by=request.user) | Q(collected_by__isnull=True, order__assigned_driver=request.user),
            order__assigned_driver=request.user,
            payment_status__in=("PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED"),
        ).exclude(payment_method="RAZORPAY").count(),
    }
    return render(request, "driver/dashboard.html", context)


@login_required
def driver_available_pickups(request):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickups = PickupRequest.objects.filter(
        request_status="PENDING", assigned_driver__isnull=True
    )
    context = _driver_pickup_list_context(request, pickups, available=True)
    context.update({"list_title": "Available Pickups", "available": True})
    return render(request, "driver/pickup_list.html", context)


@login_required
def driver_available_pickup_detail(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickup = get_object_or_404(
        PickupRequest.objects.select_related("material"), request_id=request_id,
        request_status="PENDING", assigned_driver__isnull=True,
    )
    return render(request, "driver/pickup_detail.html", {
        "pickup": pickup, "available": True,
    })


@login_required
@require_POST
def driver_accept_pickup(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    result = accept_pickup_request(request_id, request.user.pk)
    if result.outcome == PICKUP_ASSIGNMENT_OK:
        messages.success(request, f"Pickup request #{request_id} assigned. Arrange the workers required by the seller.")
    elif result.outcome == PICKUP_ASSIGNMENT_DUPLICATE:
        messages.info(request, "You are already assigned to this pickup request.")
    else:
        messages.error(request, "This pickup is no longer available.")
    if result.outcome in (PICKUP_ASSIGNMENT_OK, PICKUP_ASSIGNMENT_DUPLICATE):
        return redirect("driver-pickup-assigned-detail", request_id=request_id)
    return redirect("driver-pickup-available-list")


@login_required
def driver_assigned_pickups(request):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickups = _driver_pickups_for_user(request.user)
    context = _driver_pickup_list_context(request, pickups, available=False)
    context.update({"list_title": "My Assigned Pickups", "available": False})
    return render(request, "driver/pickup_list.html", context)


@login_required
def driver_assigned_pickup_detail(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickup = get_object_or_404(
        _driver_pickups_for_user(request.user).select_related(
            "material", "collection__seller_payment"
        ),
        request_id=request_id,
    )
    collection = getattr(pickup, "collection", None)
    seller_payment = getattr(collection, "seller_payment", None) if collection else None
    can_confirm_collection = bool(
        collection
        and collection.driver_id == request.user.pk
        and pickup.request_status == "IN_PROGRESS"
        and collection.seller_offer_status == "ACCEPTED"
        and collection.collection_status == "ACCEPTED"
        and _has_valid_offer_snapshots(collection, pickup)
    )
    can_record_seller_payment = bool(
        collection
        and seller_payment is None
        and pickup.request_status == "COMPLETED"
        and collection.driver_id == request.user.pk
        and collection.collection_status == "WAREHOUSE_PENDING"
        and collection.warehouse_verification_status == "PENDING"
        and collection.seller_offer_status == "ACCEPTED"
        and _has_valid_offer_snapshots(collection, pickup)
        and collection.total_amount > 0
    )
    return render(
        request,
        "driver/pickup_detail.html",
        {
            "pickup": pickup,
            "available": False,
            "collection": collection,
            "can_confirm_collection": can_confirm_collection,
            "seller_payment": seller_payment,
            "can_record_seller_payment": can_record_seller_payment,
            "seller_payment_form": SellerPaymentForm() if can_record_seller_payment else None,
        },
    )


@login_required
@require_POST
def driver_confirm_collection(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)

    result = confirm_physical_collection(request_id, request.user.pk)
    if result.outcome == COLLECTION_CONFIRMATION_CONFIRMED:
        messages.success(request, f"Physical collection for pickup request #{request_id} confirmed.")
    elif result.outcome == "not_found":
        messages.error(request, "This pickup is not assigned to your account or no longer exists.")
    else:
        messages.error(request, "This pickup or accepted offer is no longer eligible for collection confirmation.")
    return redirect("driver-pickup-assigned-detail", request_id=request_id)


@login_required
@require_POST
def driver_record_seller_payment(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickup = get_object_or_404(
        _driver_pickups_for_user(request.user).select_related("collection"),
        request_id=request_id,
    )
    form = SellerPaymentForm(request.POST)
    if not form.is_valid():
        errors = [str(error) for field_errors in form.errors.values() for error in field_errors]
        messages.error(request, "Please provide valid payment details: " + " ".join(errors))
        return redirect("driver-pickup-assigned-detail", request_id=request_id)
    collection = getattr(pickup, "collection", None)
    if collection is None:
        messages.error(request, "This collection is not eligible for payment recording.")
        return redirect("driver-pickup-assigned-detail", request_id=request_id)
    result = record_seller_payment(
        collection.pk,
        request.user.pk,
        form.cleaned_data["payment_method"],
        form.cleaned_data["transaction_reference"],
    )
    if result.outcome == SELLER_PAYMENT_RECORDED:
        messages.success(request, "Payment details sent to the seller for receipt confirmation.")
    elif result.outcome == SELLER_PAYMENT_DUPLICATE:
        messages.info(request, "Payment details have already been recorded for this collection.")
    elif result.outcome == SELLER_PAYMENT_NOT_FOUND:
        messages.error(request, "This pickup is not assigned to your account or no longer exists.")
    elif result.outcome == SELLER_PAYMENT_STALE:
        messages.error(request, "This payment could not be recorded because the collection changed.")
    else:
        messages.error(request, "This collection is not eligible for payment recording.")
    return redirect("driver-pickup-assigned-detail", request_id=request_id)


@login_required
@require_POST
def driver_start_pickup(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    with transaction.atomic():
        pickup = get_object_or_404(
            _driver_pickups_for_user(request.user).select_for_update(), request_id=request_id
        )
        if pickup.request_status != "ASSIGNED" and not (
            pickup.request_status == "PENDING"
            and pickup.assigned_driver_id == request.user.pk
        ):
            messages.error(request, "This pickup cannot be started in its current status.")
            return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)
        pickup.request_status = "IN_PROGRESS"
        pickup.save(update_fields=("request_status",))
    messages.success(request, f"Pickup request #{pickup.request_id} started.")
    return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)


@login_required
@require_http_methods(["GET", "POST"])
def driver_inspection(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    with transaction.atomic():
        pickup = get_object_or_404(
            _driver_pickups_for_user(request.user).select_for_update().select_related("material"),
            request_id=request_id,
        )
        if pickup.request_status != "IN_PROGRESS":
            messages.error(request, "Inspection is available only for an in-progress pickup.")
            return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)
        if Collection.objects.filter(request=pickup).exists():
            messages.error(request, "An inspection has already been submitted for this pickup.")
            return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)
        form = InspectionForm(request.POST or None, request.FILES or None)
        if request.method == "POST" and form.is_valid():
            collection = form.save(commit=False)
            collection.request = pickup
            collection.driver = request.user
            collection.collection_status = "INSPECTED"
            try:
                with transaction.atomic():
                    collection.save()
            except IntegrityError:
                messages.error(request, "An inspection has already been submitted for this pickup.")
                return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)
            try:
                # The service has its own atomic savepoint. Exceptions reach here only
                # after that savepoint has rolled back, leaving this inspection intact.
                result = generate_seller_offer(collection.pk)
            except Exception:
                logger.exception(
                    "Offer generation failed for inspection collection %s",
                    collection.pk,
                )
                messages.warning(
                    request,
                    "Inspection saved, but offer generation failed and requires admin resolution.",
                )
                return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)
            if result.outcome == OFFER_GENERATED:
                messages.success(request, "Inspection submitted and a seller offer was generated.")
            elif result.outcome == OFFER_AMOUNT_OVERFLOW:
                messages.warning(
                    request,
                    "Inspection saved, but the calculated offer exceeds the supported amount range and requires admin resolution.",
                )
            elif result.outcome == OFFER_MISSING_RATE:
                messages.info(request, "Inspection saved. No active rate matches; the offer needs admin resolution.")
            elif result.outcome == OFFER_AMBIGUOUS_RATE:
                messages.info(request, "Inspection saved. Multiple active rates match; the offer needs admin resolution.")
            elif result.outcome == OFFER_INVALID_RATE:
                messages.info(request, "Inspection saved. The matching active purchase rate is invalid; the offer needs admin resolution.")
            elif result.outcome == OFFER_REJECTED_GRADE:
                messages.info(request, "Inspection saved as rejected. No seller offer was generated.")
            else:
                messages.warning(request, "Inspection saved, but an offer could not be generated and needs review.")
            return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)
    return render(request, "driver/inspection_form.html", {"pickup": pickup, "form": form})
