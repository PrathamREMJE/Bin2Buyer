from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.permissions import get_active_buyer_context
from .models import Notification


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
