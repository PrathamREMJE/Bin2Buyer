import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from .models import Notification


logger = logging.getLogger(__name__)


def _schedule_notifications(user_ids, message, notification_type, target_url="", title=""):
    try:
        recipient_ids = tuple(set(user_ids))
    except Exception:
        logger.exception("Could not prepare in-app notification recipients")
        return
    if not recipient_ids:
        return

    def create_notifications():
        User = get_user_model()
        try:
            recipients = User.objects.filter(
                pk__in=recipient_ids,
                status="ACTIVE",
            ).only("pk")
            for recipient in recipients:
                try:
                    exists = Notification.objects.filter(
                        user_id=recipient.pk,
                        notification_type=notification_type,
                        title=title,
                        message=message,
                    ).exists()
                    if not exists:
                        Notification.objects.create(
                            user_id=recipient.pk,
                            title=title,
                            notification_type=notification_type,
                            message=message,
                            target_url=target_url,
                        )
                except Exception:
                    logger.exception("Could not create in-app notification for user %s", recipient.pk)
        except Exception:
            logger.exception("Could not load in-app notification recipients")

    transaction.on_commit(create_notifications)


def notify_admins_after_commit(permission, message, notification_type, target_url="", title=""):
    try:
        User = get_user_model()
        permissions = (permission,) if isinstance(permission, str) else tuple(permission)
        permission_filter = Q(is_superuser=True)
        for code in permissions:
            app_label, codename = code.split(".", 1)
            permission_filter |= Q(
                user_permissions__content_type__app_label=app_label,
                user_permissions__codename=codename,
            ) | Q(
                groups__permissions__content_type__app_label=app_label,
                groups__permissions__codename=codename,
            )
        recipient_ids = User.objects.filter(
            role="ADMIN", status="ACTIVE", is_staff=True,
        ).filter(permission_filter).values_list("pk", flat=True).distinct()
        _schedule_notifications(recipient_ids, message, notification_type, target_url, title)
    except Exception:
        logger.exception("Could not prepare admin notification recipients")


def notify_buyer_organization_after_commit(organization_id, message, notification_type, target_url="", title=""):
    try:
        User = get_user_model()
        recipients = User.objects.filter(
            organization_id=organization_id,
            organization__status="ACTIVE",
            role__in=("BUYER_ADMIN", "BUYER_MANAGER"),
            status="ACTIVE",
            is_staff=False,
        ).values_list("pk", flat=True)
        _schedule_notifications(recipients, message, notification_type, target_url, title)
    except Exception:
        logger.exception("Could not prepare buyer notification recipients")


def notify_driver_after_commit(driver_id, message, notification_type, target_url="", title=""):
    try:
        User = get_user_model()
        recipients = User.objects.filter(
            pk=driver_id,
            role="DRIVER",
            status="ACTIVE",
            is_staff=False,
        ).values_list("pk", flat=True)
        _schedule_notifications(recipients, message, notification_type, target_url, title)
    except Exception:
        logger.exception("Could not prepare driver notification recipient")


def notify_drivers_after_commit(message, notification_type, target_url="", title=""):
    """Notify all active, non-staff drivers about newly available work."""
    try:
        User = get_user_model()
        recipients = User.objects.filter(
            role="DRIVER", status="ACTIVE", is_staff=False,
        ).values_list("pk", flat=True)
        _schedule_notifications(recipients, message, notification_type, target_url, title)
    except Exception:
        logger.exception("Could not prepare active driver notification recipients")


def notify_user_after_commit(user_id, message, notification_type, target_url="", title=""):
    """Schedule an in-app notification for one active user."""
    try:
        User = get_user_model()
        recipients = User.objects.filter(pk=user_id, status="ACTIVE").values_list("pk", flat=True)
        _schedule_notifications(recipients, message, notification_type, target_url, title)
    except Exception:
        logger.exception("Could not prepare user notification recipient")
