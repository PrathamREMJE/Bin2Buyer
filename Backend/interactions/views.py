from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from accounts.permissions import get_active_buyer_context, seller_required
from .forms import SellerComplaintForm, SellerFeedbackForm
from .models import Complaint, Feedback, Notification


def _notifications_allowed(user):
    if not user.is_authenticated or user.status != "ACTIVE":
        return False
    if user.role in ("BUYER_ADMIN", "BUYER_MANAGER"):
        return get_active_buyer_context(user) is not None
    if user.role == "ADMIN":
        return user.is_staff
    return user.role in ("DRIVER", "SELLER") and not user.is_staff


def notifications_required(view_func):
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        is_admin_path = request.path.startswith("/admin/")
        if not request.user.is_authenticated:
            login_url = reverse("admin:login") if is_admin_path else None
            return redirect_to_login(request.get_full_path(), login_url=login_url)
        if not _notifications_allowed(request.user):
            return HttpResponseForbidden("You do not have access to notifications.")
        return view_func(request, *args, **kwargs)
    return wrapped


@notifications_required
@require_GET
def notification_list(request):
    notifications = Notification.objects.filter(user=request.user).order_by("-created_at", "-notification_id")
    context = {
        "notifications": notifications,
        "unread_count": notifications.filter(is_read=False).count(),
    }
    template = "admin/interactions/notifications.html" if request.path.startswith("/admin/") else "interactions/notifications.html"
    return render(request, template, context)


@notifications_required
@require_POST
def notification_mark_read(request, notification_id):
    notification = get_object_or_404(Notification, pk=notification_id, user=request.user)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=("is_read",))
    route_name = "admin-notification-list" if request.path.startswith("/admin/") else "notification-list"
    return redirect(route_name)


@notifications_required
@require_POST
def notification_open(request, notification_id):
    notification = get_object_or_404(Notification, pk=notification_id, user=request.user)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=("is_read",))
    route_name = "admin-notification-list" if request.path.startswith("/admin/") else "notification-list"
    if notification.target_url and url_has_allowed_host_and_scheme(
        notification.target_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(notification.target_url)
    return redirect(route_name)


@notifications_required
@require_POST
def notification_mark_all_read(request):
    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    route_name = "admin-notification-list" if request.path.startswith("/admin/") else "notification-list"
    return redirect(route_name)


def _seller_support_context(user, complaint_form=None, feedback_form=None):
    return {
        "complaint_form": complaint_form or SellerComplaintForm(user=user, prefix="complaint"),
        "feedback_form": feedback_form or SellerFeedbackForm(user=user, prefix="feedback"),
        "complaints": Complaint.objects.filter(user=user).select_related(
            "pickup_request"
        ).order_by("-created_at"),
        "feedback_entries": Feedback.objects.filter(user=user).select_related(
            "pickup_request", "driver"
        ).order_by("-created_at"),
    }


@seller_required
@require_GET
def seller_support(request):
    return render(
        request,
        "seller/support.html",
        _seller_support_context(request.user),
    )


@seller_required
@require_POST
def seller_support_submit(request):
    submission_type = request.POST.get("submission_type")
    if submission_type == "complaint":
        complaint_form = SellerComplaintForm(
            request.POST,
            user=request.user,
            prefix="complaint",
        )
        if complaint_form.is_valid():
            complaint_form.save()
            messages.success(request, "Your complaint has been submitted.")
            return redirect("seller-support")
        context = _seller_support_context(request.user, complaint_form=complaint_form)
    elif submission_type == "feedback":
        feedback_form = SellerFeedbackForm(
            request.POST,
            user=request.user,
            prefix="feedback",
        )
        if feedback_form.is_valid():
            feedback_form.save()
            messages.success(request, "Thank you for sharing your feedback.")
            return redirect("seller-support")
        context = _seller_support_context(request.user, feedback_form=feedback_form)
    else:
        messages.error(request, "Choose a valid support submission type.")
        return redirect("seller-support")

    messages.error(request, "Please correct the highlighted fields and try again.")
    return render(request, "seller/support.html", context)
