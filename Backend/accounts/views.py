from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.shortcuts import render, redirect
from django.views.decorators.http import require_POST, require_http_methods

from accounts.forms import RegistrationForm, LoginForm
from accounts.models import User
from organizations.models import BuyerOrganization


@require_http_methods(["GET", "POST"])
def register_view(request):

    if request.user.is_authenticated:
        return redirect("home")

    if request.method == "POST":

        form = RegistrationForm(request.POST)

        if form.is_valid():

            data = form.cleaned_data

            full_name = (
                data["first_name"].strip()
                + " "
                + data["last_name"].strip()
            )

            account_type = data["account_type"]

            try:

                with transaction.atomic():

                    organization = None

                    if account_type == "business":

                        organization = BuyerOrganization.objects.create(
                            company_name=data["organisation_name"].strip(),
                            company_email=data["email"],
                            company_phone=data["phone"],
                            company_address=data["company_address"].strip(),
                            business_type=data["business_type"].strip()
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
                        organization=organization
                    )

                login(
                    request,
                    user,
                    backend="django.contrib.auth.backends.ModelBackend"
                )

                messages.success(
                    request,
                    "Your Bin2Buyer account has been created successfully."
                )

                return redirect("home")

            except IntegrityError:

                messages.error(
                    request,
                    "An account with these details could not be created. Please try again."
                )

        else:

            messages.error(
                request,
                "Please correct the errors in the registration form."
            )

    else:

        form = RegistrationForm()

    return render(
        request,
        "auth/register.html",
        {
            "form": form
        }
    )


@require_http_methods(["GET", "POST"])
def login_view(request):

    if request.user.is_authenticated:
        return redirect("home")

    form = LoginForm(request.POST or None)

    if request.method == "POST" and form.is_valid():

        email = form.cleaned_data["email"].strip().lower()
        password = form.cleaned_data["password"]

        user = authenticate(
            request,
            username=email,
            password=password
        )

        if user is not None:

            if user.status != "ACTIVE":

                messages.error(
                    request,
                    "Your account is inactive. Please contact the administrator."
                )

                return render(
                    request,
                    "auth/login.html",
                    {"form": form}
                )

            login(request, user)

            messages.success(
                request,
                f"Welcome back, {user.name}!"
            )

            return redirect("home")

        messages.error(
            request,
            "Invalid email or password."
        )

    return render(
        request,
        "auth/login.html",
        {"form": form}
    )


@login_required
@require_POST
def logout_view(request):

    logout(request)

    messages.success(
        request,
        "You have been logged out successfully."
    )

    return redirect("home")
