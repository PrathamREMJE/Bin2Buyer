from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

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
