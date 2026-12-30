from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponseForbidden


def seller_required(view_func):
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if (
            request.user.is_staff
            or request.user.role != "SELLER"
            or request.user.status != "ACTIVE"
        ):
            return HttpResponseForbidden("You do not have access to Seller Portal.")
        return view_func(request, *args, **kwargs)

    return wrapped


def get_active_buyer_context(user):
    if not user.is_authenticated:
        return None
    if getattr(user, "is_staff", False):
        return None
    if getattr(user, "status", None) != "ACTIVE":
        return None
    if getattr(user, "role", None) not in ("BUYER_ADMIN", "BUYER_MANAGER"):
        return None
    organization = getattr(user, "organization", None)
    if organization is None or organization.status != "ACTIVE":
        return None
    return organization


def buyer_required(view_func):
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        organization = get_active_buyer_context(request.user)
        if not request.user.is_authenticated:
            if getattr(request.user, "status", None) == "INACTIVE":
                return HttpResponseForbidden("Inactive accounts cannot access buyer operations.")
            return redirect_to_login(request.get_full_path())
        if organization is None:
            return HttpResponseForbidden("You do not have access to buyer operations.")
        request.buyer_organization = organization
        return view_func(request, *args, **kwargs)

    return wrapped


def buyer_admin_required(view_func):
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        organization = get_active_buyer_context(request.user)
        if not request.user.is_authenticated:
            if getattr(request.user, "status", None) == "INACTIVE":
                return HttpResponseForbidden("Inactive accounts cannot create Buyer Managers.")
            return redirect_to_login(request.get_full_path())
        if organization is None or request.user.role != "BUYER_ADMIN":
            return HttpResponseForbidden("Only an active Buyer Admin can perform this action.")
        request.buyer_organization = organization
        return view_func(request, *args, **kwargs)

    return wrapped


def buyer_object_404(queryset, *, organization, **lookup):
    try:
        return queryset.get(organization=organization, **lookup)
    except queryset.model.DoesNotExist:
        raise Http404
