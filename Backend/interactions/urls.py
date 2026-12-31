from django.urls import path

from . import views


urlpatterns = [
    path("notifications/", views.notification_list, name="notification-list"),
    path("notifications/<int:notification_id>/read/", views.notification_mark_read, name="notification-mark-read"),
    path("notifications/<int:notification_id>/open/", views.notification_open, name="notification-open"),
    path("notifications/read-all/", views.notification_mark_all_read, name="notification-mark-all-read"),
    path("seller/support/", views.seller_support, name="seller-support"),
    path("seller/support/submit/", views.seller_support_submit, name="seller-support-submit"),
    path("admin/notifications/", views.notification_list, name="admin-notification-list"),
    path("admin/notifications/<int:notification_id>/read/", views.notification_mark_read, name="admin-notification-mark-read"),
    path("admin/notifications/<int:notification_id>/open/", views.notification_open, name="admin-notification-open"),
    path("admin/notifications/read-all/", views.notification_mark_all_read, name="admin-notification-mark-all-read"),
]
