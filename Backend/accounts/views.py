from django.contrib import messages
from django.contrib.auth import (
    authenticate,
    login,
    logout,
    update_session_auth_hash,
)
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q, Sum
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from accounts.forms import LoginForm, RegistrationForm, SellerProfileForm
from accounts.models import User
from accounts.permissions import buyer_required, seller_required
from organizations.models import BuyerOrganization
from orders.models import BuyerOrder, BuyerPayment, Delivery
from waste_collection.models import PickupRequest, SellerPayment


def _get_dashboard_route_for_user(user):
    if user.role == "SELLER":
        return "seller-dashboard"
    if user.role == "DRIVER":
        return "driver-dashboard"
    if user.role in ("BUYER_ADMIN", "BUYER_MANAGER"):
        return "buyer-dashboard"
    return "home"


def _is_safe_public_next_url(request, next_url):
    if not next_url:
        return False
    if not url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return False
    # Never redirect public users into the admin prefix
    if next_url == "/admin" or next_url.startswith("/admin/"):
        return False
    return True


@require_http_methods(["GET", "POST"])
def register_view(request):

    if request.user.is_authenticated:
        return redirect(_get_dashboard_route_for_user(request.user))

    if request.method == "POST":
        form = RegistrationForm(request.POST)

        if form.is_valid():
            data = form.cleaned_data
            full_name = f"{data['first_name']} {data['last_name']}".strip()
            account_type = data["account_type"]

            try:
                with transaction.atomic():
                    organization = None

                    if account_type == "business":
                        organization = BuyerOrganization.objects.create(
                            company_name=data["organisation_name"],
                            company_email=data["email"],
                            company_phone=data["phone"],
                            company_address=data["company_address"],
                            business_type=data["business_type"],
                        )

                    role = (
                        "BUYER_ADMIN"
                        if account_type == "business"
                        else "SELLER"
                    )

                    user = User.objects.create_user(
                        email=data["email"],
                        name=full_name,
                        password=data["password"],
                        phone=data["phone"],
                        role=role,
                        organization=organization,
                    )

                login(
                    request,
                    user,
                    backend="django.contrib.auth.backends.ModelBackend",
                )

                messages.success(
                    request,
                    "Your Bin2Buyer account has been created successfully.",
                )

                return redirect(_get_dashboard_route_for_user(user))

            except IntegrityError:
                form.add_error(
                    None,
                    "We could not create your account with these details. Please check your entries and try again.",
                )
        else:
            messages.error(
                request,
                "Please review the highlighted fields below and try again.",
            )
    else:
        initial_type = request.GET.get("type", "individual")
        if initial_type not in ("individual", "business"):
            initial_type = "individual"
        form = RegistrationForm(initial={"account_type": initial_type})

    return render(
        request,
        "auth/register.html",
        {"form": form},
    )


@require_http_methods(["GET", "POST"])
def login_view(request):

    if request.user.is_authenticated:
        return redirect(_get_dashboard_route_for_user(request.user))

    next_url = request.POST.get("next") or request.GET.get("next", "")

    if request.method == "POST":
        form = LoginForm(request.POST)

        if form.is_valid():
            email = form.cleaned_data["email"].strip().lower()
            password = form.cleaned_data["password"]

            candidate = User.objects.filter(email__iexact=email).first()

            if candidate is not None and candidate.check_password(password):
                if candidate.status != "ACTIVE":
                    form.add_error(
                        None,
                        "Your account is inactive. Please contact support for assistance.",
                    )
                    return render(
                        request,
                        "auth/login.html",
                        {"form": form, "next": next_url},
                    )

                if candidate.is_staff or candidate.role == "ADMIN":
                    form.add_error(None, "Invalid email or password.")
                    return render(
                        request,
                        "auth/login.html",
                        {"form": form, "next": next_url},
                    )

            user = authenticate(
                request,
                username=email,
                password=password,
            )

            if user is not None and not (user.is_staff or user.role == "ADMIN"):
                login(request, user)
                messages.success(
                    request,
                    f"Welcome back, {user.name}!",
                )
                if _is_safe_public_next_url(request, next_url):
                    return redirect(next_url)
                return redirect(_get_dashboard_route_for_user(user))

            form.add_error(None, "Invalid email or password.")
    else:
        form = LoginForm()

    return render(
        request,
        "auth/login.html",
        {"form": form, "next": next_url},
    )


@login_required
@require_POST
def logout_view(request):

    logout(request)

    messages.success(
        request,
        "You have been logged out successfully.",
    )

    return redirect("home")


@seller_required
def seller_dashboard_view(request):
    seller_requests = PickupRequest.objects.filter(seller=request.user).select_related(
        "material", "assigned_driver"
    )
    seller_payments = SellerPayment.objects.filter(
        seller=request.user, collection__request__seller=request.user
    )
    context = {
        "total_requests": seller_requests.count(),
        "pending_requests": seller_requests.filter(
            request_status="PENDING", assigned_driver__isnull=True
        ).count(),
        "active_requests": seller_requests.filter(
            request_status__in=("ASSIGNED", "IN_PROGRESS")
        ).count() + seller_requests.filter(
            request_status="PENDING", assigned_driver__isnull=False
        ).count(),
        "completed_requests": seller_requests.filter(request_status="COMPLETED").count(),
        "recent_requests": seller_requests.select_related("material").order_by("-created_at")[:5],
        "received_earnings": seller_payments.filter(payment_status="PAID").aggregate(
            total=Sum("amount")
        )["total"] or 0,
        "awaiting_payment_amount": seller_payments.filter(payment_status="PENDING_SELLER_CONFIRMATION").aggregate(
            total=Sum("amount")
        )["total"] or 0,
        "payments_awaiting_confirmation": seller_payments.filter(
            payment_status="PENDING_SELLER_CONFIRMATION"
        ).count(),
        "disputed_payment_count": seller_payments.filter(payment_status="DISPUTED").count(),
    }
    return render(request, "seller/dashboard.html", context)


@seller_required
@require_http_methods(["GET", "POST"])
def seller_profile_view(request):
    form = SellerProfileForm(
        request.POST or None,
        instance=request.user,
    )
    if request.method == "POST":
        if form.is_valid():
            form.save()
            messages.success(request, "Your profile has been updated.")
            return redirect("seller-profile")
        messages.error(request, "Please correct the highlighted profile details.")

    return render(request, "seller/profile.html", {"form": form})


@seller_required
@require_http_methods(["GET", "POST"])
def seller_settings_view(request):
    form = PasswordChangeForm(
        request.user,
        request.POST or None,
    )
    if request.method == "POST":
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            messages.success(request, "Your password has been changed.")
            return redirect("seller-settings")
        messages.error(request, "Please review the password requirements below.")

    return render(request, "seller/settings.html", {"form": form})


@buyer_required
def buyer_dashboard_view(request):
    organization_orders = BuyerOrder.objects.filter(
        organization=request.buyer_organization
    )
    active_managers = (
        User.objects.filter(
            organization=request.buyer_organization,
            role="BUYER_MANAGER",
            status="ACTIVE",
        ).order_by("name")
        if request.user.role == "BUYER_ADMIN"
        else User.objects.none()
    )
    recent_orders = (
        organization_orders.select_related("rate", "rate__material", "requested_by")
        .prefetch_related(Prefetch("payments", queryset=BuyerPayment.objects.order_by("-payment_id")))
        .order_by("-order_date")[:5]
    )
    recent_deliveries = (
        Delivery.objects.filter(order__organization=request.buyer_organization)
        .select_related("order", "order__rate", "order__rate__material", "driver")
        .order_by("-delivery_id")[:5]
    )

    return render(
        request,
        "buyer/dashboard.html",
        {
            "organization": request.buyer_organization,
            "managers": active_managers,
            "active_orders_count": organization_orders.filter(
                order_status__in=("READY_FOR_DRIVER", "APPROVED", "ASSIGNED", "OUT_FOR_DELIVERY")
            ).count(),
            "awaiting_driver_count": organization_orders.filter(
                order_status="READY_FOR_DRIVER"
            ).count(),
            "pending_approvals_count": organization_orders.filter(order_status="PENDING").count(),
            "upcoming_deliveries_count": Delivery.objects.filter(
                order__organization=request.buyer_organization,
                delivery_status__in=("PENDING", "OUT_FOR_DELIVERY"),
            ).count(),
            "deliveries_awaiting_confirmation_count": Delivery.objects.filter(
                order__organization=request.buyer_organization,
                delivery_status="DELIVERED",
                buyer_confirmation="PENDING",
            ).count(),
            "recent_orders": recent_orders,
            "recent_deliveries": recent_deliveries,
            "active_managers_count": active_managers.count(),
        },
    )
