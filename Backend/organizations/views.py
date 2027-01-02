from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import User
from accounts.permissions import buyer_admin_required
from .forms import BuyerManagerForm


@buyer_admin_required
@require_http_methods(["GET", "POST"])
def buyer_manager_create(request):
    if request.method == "POST":
        form = BuyerManagerForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            try:
                with transaction.atomic():
                    User.objects.create_user(
                        email=data["email"],
                        name=data["name"],
                        password=data["password"],
                        phone=data["phone"],
                        role="BUYER_MANAGER",
                        organization=request.buyer_organization,
                        status="ACTIVE",
                    )
            except IntegrityError:
                form.add_error("email", "An account with this email already exists.")
            else:
                messages.success(request, f"{data['name']} was added as a Buyer Manager.")
                return redirect("buyer-dashboard")
    else:
        form = BuyerManagerForm()

    return render(
        request,
        "buyer/manager_create.html",
        {"form": form, "organization": request.buyer_organization},
    )


@buyer_admin_required
@require_POST
def buyer_manager_remove(request, manager_id):
    if manager_id == request.user.pk:
        return HttpResponseForbidden("Buyer Admin accounts cannot remove themselves as managers.")

    with transaction.atomic():
        manager = get_object_or_404(
            User.objects.select_for_update(),
            user_id=manager_id,
            organization=request.buyer_organization,
            role="BUYER_MANAGER",
            status="ACTIVE",
        )
        manager.status = "INACTIVE"
        manager.save(update_fields=("status",))

    messages.success(request, f"{manager.name}'s manager access was removed.")
    return redirect("buyer-dashboard")
