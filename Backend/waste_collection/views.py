from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from .forms import PickupRequestForm
from .models import PickupRequest


def _seller_only(request):
    return not request.user.is_staff and request.user.role == "SELLER"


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
    return render(
        request,
        "seller/pickup_request_detail.html",
        {"pickup": pickup, "collection": collection},
    )
