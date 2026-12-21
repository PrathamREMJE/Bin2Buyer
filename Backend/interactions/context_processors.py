from .views import _notifications_allowed
from django.urls import reverse


def notification_summary(request):
    if not _notifications_allowed(request.user):
        return {"unread_notification_count": 0, "notification_list_url": reverse("notification-list")}
    return {
        "unread_notification_count": request.user.notifications.filter(is_read=False).count(),
        "notification_list_url": reverse(
            "admin-notification-list" if request.user.role == "ADMIN" else "notification-list"
        ),
    }
