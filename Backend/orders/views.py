from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from accounts.permissions import buyer_object_404, buyer_required
from .forms import BuyerOrderForm
from .models import BuyerOrder
from .services import create_pending_order, eligible_catalogue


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
