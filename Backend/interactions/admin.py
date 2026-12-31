
from django.contrib import admin

from .models import (
    Complaint,
    Feedback,
    Notification
)


@admin.register(Complaint)
class ComplaintAdmin(admin.ModelAdmin):

    list_display = (
        'complaint_id',
        'user',
        'subject',
        'status',
        'created_at',
        'resolved_at',
    )

    list_filter = (
        'status',
        'created_at',
    )

    search_fields = (
        'subject',
        'user__email',
        'description',
    )

    readonly_fields = (
        'created_at',
    )


@admin.register(Feedback)
class FeedbackAdmin(admin.ModelAdmin):

    list_display = (
        'feedback_id',
        'user',
        'driver',
        'rating',
        'created_at',
    )

    list_filter = (
        'rating',
        'created_at',
    )

    search_fields = (
        'user__email',
        'driver__email',
        'comment',
    )

    readonly_fields = (
        'created_at',
    )


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):

    list_display = (
        'notification_id',
        'user',
        'title',
        'notification_type',
        'is_read',
        'created_at',
    )

    list_filter = (
        'notification_type',
        'is_read',
        'created_at',
    )

    search_fields = (
        'user__email',
        'title',
        'message',
    )

    readonly_fields = (
        'created_at',
    )
