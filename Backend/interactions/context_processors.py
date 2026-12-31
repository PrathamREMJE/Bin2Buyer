from .views import _notifications_allowed
from django.urls import reverse


def notification_summary(request):
    if not _notifications_allowed(request.user):
        return {
            "unread_notification_count": 0,
            "recent_notifications": (),
            "notification_list_url": reverse("notification-list"),
        }
    notifications = request.user.notifications.order_by("-created_at", "-notification_id")
    return {
        "unread_notification_count": notifications.filter(is_read=False).count(),
        "recent_notifications": notifications[:5],
        "notification_list_url": reverse(
            "admin-notification-list" if request.user.role == "ADMIN" else "notification-list"
        ),
    }
