import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

<<<<<<< HEAD
from .forms import InspectionForm, PickupRequestForm, SellerPaymentForm, WastePhotoForm
from .models import Collection, PickupRequest
=======
from accounts.permissions import seller_required

from .forms import InspectionForm, PickupRequestForm, SellerPaymentForm, WastePhotoForm
from .models import Collection, PickupRequest, SellerPayment
>>>>>>> upstream/main
from .services import (
    OFFER_AMBIGUOUS_RATE,
    OFFER_AMOUNT_OVERFLOW,
    OFFER_GENERATED,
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

    pickups = PickupRequest.objects.filter(seller=request.user).select_related("material").order_by("-created_at")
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
    return render(
        request,
        "seller/pickup_request_detail.html",
        {
            "pickup": pickup,
            "collection": collection,
            "seller_payment": seller_payment,
            "can_decide_offer": can_decide_offer,
        },
    )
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

@seller_required
@require_http_methods(["GET"])
def seller_payment_history(request):
    payments = SellerPayment.objects.filter(
        seller=request.user,
        collection__request__seller=request.user,
    ).select_related(
        "collection__request",
        "collection__request__material",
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
        {"page_obj": page_obj, "status_filter": status_filter},
    )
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


@login_required
def driver_dashboard(request):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    mine = PickupRequest.objects.filter(assigned_driver=request.user)
    context = {
        "available_count": PickupRequest.objects.filter(request_status="PENDING", assigned_driver__isnull=True).count(),
        "assigned_count": mine.filter(request_status="ASSIGNED").count(),
        "in_progress_count": mine.filter(request_status="IN_PROGRESS").count(),
        "completed_count": mine.filter(request_status="COMPLETED").count(),
        "inspected_count": Collection.objects.filter(driver=request.user, collection_status="INSPECTED").count(),
        "recent_pickups": mine.select_related("material").order_by("-created_at")[:5],
    }
    return render(request, "driver/dashboard.html", context)


@login_required
def driver_available_pickups(request):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickups = PickupRequest.objects.filter(
        request_status="PENDING", assigned_driver__isnull=True
    ).select_related("material").order_by("preferred_date", "preferred_time", "created_at")
    return render(request, "driver/pickup_list.html", {"pickups": pickups, "list_title": "Available Pickups", "available": True})


@login_required
def driver_available_pickup_detail(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickup = get_object_or_404(
        PickupRequest.objects.select_related("material"), request_id=request_id,
        request_status="PENDING", assigned_driver__isnull=True,
    )
    return render(request, "driver/pickup_detail.html", {"pickup": pickup, "available": True})


@login_required
@require_POST
def driver_accept_pickup(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    with transaction.atomic():
        try:
            pickup = PickupRequest.objects.select_for_update().get(request_id=request_id)
        except PickupRequest.DoesNotExist:
            return get_object_or_404(PickupRequest, request_id=request_id)
        if pickup.request_status != "PENDING" or pickup.assigned_driver_id is not None:
            messages.error(request, "This pickup is no longer available.")
            return redirect("driver-pickup-available-list")
        pickup.assigned_driver = request.user
        pickup.request_status = "ASSIGNED"
        pickup.save(update_fields=("assigned_driver", "request_status"))
    messages.success(request, f"Pickup request #{pickup.request_id} is now assigned to you.")
    return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)


@login_required
def driver_assigned_pickups(request):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickups = PickupRequest.objects.filter(assigned_driver=request.user).select_related("material").order_by("preferred_date", "preferred_time", "-created_at")
    return render(request, "driver/pickup_list.html", {"pickups": pickups, "list_title": "My Assigned Pickups", "available": False})


@login_required
def driver_assigned_pickup_detail(request, request_id):
    if not _active_driver_only(request):
        return _driver_forbidden(request)
    pickup = get_object_or_404(
        PickupRequest.objects.select_related("material", "collection__seller_payment"), request_id=request_id,
        assigned_driver=request.user,
    )
    collection = getattr(pickup, "collection", None)
    seller_payment = getattr(collection, "seller_payment", None) if collection else None
    can_confirm_collection = bool(
        collection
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
        PickupRequest.objects.select_related("collection"),
        request_id=request_id,
        assigned_driver=request.user,
    )
    form = SellerPaymentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please provide valid payment details.")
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
        messages.success(request, "Payment details recorded and are pending admin verification.")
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
        pickup = get_object_or_404(PickupRequest.objects.select_for_update(), request_id=request_id, assigned_driver=request.user)
        if pickup.request_status != "ASSIGNED":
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
            PickupRequest.objects.select_for_update().select_related("material"),
            request_id=request_id, assigned_driver=request.user,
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
            elif result.outcome == OFFER_REJECTED_GRADE:
                messages.info(request, "Inspection saved as rejected. No seller offer was generated.")
            else:
                messages.warning(request, "Inspection saved, but an offer could not be generated and needs review.")
            return redirect("driver-pickup-assigned-detail", request_id=pickup.request_id)
    return render(request, "driver/inspection_form.html", {"pickup": pickup, "form": form})
