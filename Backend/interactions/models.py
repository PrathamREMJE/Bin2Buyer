
from django.db import models
from django.conf import settings


class Complaint(models.Model):

    STATUS_CHOICES = [
        ('OPEN', 'Open'),
        ('IN_PROGRESS', 'In Progress'),
        ('RESOLVED', 'Resolved'),
        ('CLOSED', 'Closed'),
    ]

    complaint_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='complaints'
    )

    pickup_request = models.ForeignKey(
        'waste_collection.PickupRequest',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='complaints'
    )

    order = models.ForeignKey(
        'orders.BuyerOrder',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='complaints'
    )

    subject = models.CharField(
        max_length=150
    )

    description = models.TextField()

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='OPEN'
    )

    admin_remarks = models.TextField(
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    resolved_at = models.DateTimeField(
        null=True,
        blank=True
    )

    def __str__(self):
        return f"Complaint #{self.complaint_id}"

    class Meta:
        verbose_name = "Complaint"
        verbose_name_plural = "Complaints"


class Feedback(models.Model):

    feedback_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='given_feedback'
    )

    driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='received_feedback'
    )

    pickup_request = models.ForeignKey(
        'waste_collection.PickupRequest',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='feedback'
    )

    order = models.ForeignKey(
        'orders.BuyerOrder',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='feedback'
    )

    rating = models.PositiveSmallIntegerField()

    comment = models.TextField(
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"Feedback #{self.feedback_id}"

    class Meta:
        verbose_name = "Feedback"
        verbose_name_plural = "Feedback"


class Notification(models.Model):

    TYPE_CHOICES = [
        ('PICKUP', 'Pickup Update'),
        ('ORDER', 'Order Update'),
        ('PAYMENT', 'Payment Update'),
        ('DELIVERY', 'Delivery Update'),
        ('COMPLAINT', 'Complaint Update'),
        ('GENERAL', 'General'),
    ]

    notification_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications'
    )

    title = models.CharField(
        max_length=120,
        blank=True,
        default="",
    )

    message = models.TextField()

    target_url = models.CharField(
        max_length=500,
        blank=True,
    )

    notification_type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
        default='GENERAL'
    )

    is_read = models.BooleanField(
        default=False
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"Notification #{self.notification_id}"

    class Meta:
        verbose_name = "Notification"
        verbose_name_plural = "Notifications"
        ordering = ['-created_at']
