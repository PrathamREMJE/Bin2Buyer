from django.urls import path

from . import views


urlpatterns = [
    path("notifications/", views.notification_list, name="notification-list"),
    path("notifications/<int:notification_id>/read/", views.notification_mark_read, name="notification-mark-read"),
    path("admin/notifications/", views.notification_list, name="admin-notification-list"),
    path("admin/notifications/<int:notification_id>/read/", views.notification_mark_read, name="admin-notification-mark-read"),
]
