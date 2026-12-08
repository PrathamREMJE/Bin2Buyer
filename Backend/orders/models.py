
from django.db import models
from django.conf import settings


class BuyerOrder(models.Model):

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
        ('ASSIGNED', 'Assigned'),
        ('OUT_FOR_DELIVERY', 'Out for Delivery'),
        ('DELIVERED', 'Delivered'),
        ('CANCELLED', 'Cancelled'),
    ]

    order_id = models.AutoField(primary_key=True)

    organization = models.ForeignKey(
        'organizations.BuyerOrganization',
        on_delete=models.PROTECT,
        related_name='orders'
    )

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='buyer_orders'
    )

    rate = models.ForeignKey(
        'materials.MaterialRate',
        on_delete=models.PROTECT,
        related_name='buyer_orders'
    )

    requested_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3
    )

    approved_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True
    )

    selling_rate = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    total_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True
    )

    delivery_address = models.CharField(
        max_length=255
    )

    order_status = models.CharField(
        max_length=30,
        choices=STATUS_CHOICES,
        default='PENDING'
    )

    assigned_driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_deliveries'
    )

    invoice_number = models.CharField(
        max_length=50,
        unique=True,
        null=True,
        blank=True
    )

    order_date = models.DateTimeField(
        auto_now_add=True
    )

    instructions = models.TextField(
        blank=True
    )

    def __str__(self):
        return f"Order #{self.order_id}"


class Delivery(models.Model):

    CONFIRMATION_CHOICES = [
        ('PENDING', 'Pending'),
        ('ACCEPTED', 'Accepted'),
        ('REJECTED', 'Rejected'),
    ]

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('OUT_FOR_DELIVERY', 'Out for Delivery'),
        ('DELIVERED', 'Delivered'),
        ('REJECTED', 'Rejected'),
    ]

    delivery_id = models.AutoField(primary_key=True)

    order = models.OneToOneField(
        BuyerOrder,
        on_delete=models.PROTECT,
        related_name='delivery'
    )

    driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='delivery_records'
    )

    delivered_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True
    )

    buyer_confirmation = models.CharField(
        max_length=20,
        choices=CONFIRMATION_CHOICES,
        default='PENDING'
    )

    rejection_reason = models.TextField(
        blank=True
    )

    delivery_photo = models.ImageField(
        upload_to='delivery_photos/',
        null=True,
        blank=True
    )

    delivery_status = models.CharField(
        max_length=30,
        choices=STATUS_CHOICES,
        default='PENDING'
    )

    delivery_date = models.DateTimeField(
        null=True,
        blank=True
    )

    def __str__(self):
        return f"Delivery #{self.delivery_id}"


class BuyerPayment(models.Model):

    METHOD_CHOICES = [
        ('UPI', 'UPI'),
        ('BANK', 'Bank Transfer'),
    ]

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('PAID', 'Paid'),
        ('FAILED', 'Failed'),
    ]

    payment_id = models.AutoField(primary_key=True)

    order = models.OneToOneField(
        BuyerOrder,
        on_delete=models.PROTECT,
        related_name='payment'
    )

    organization = models.ForeignKey(
        'organizations.BuyerOrganization',
        on_delete=models.PROTECT,
        related_name='payments'
    )

    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='buyer_payments'
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2
    )

    payment_method = models.CharField(
        max_length=10,
        choices=METHOD_CHOICES
    )

    transaction_reference = models.CharField(
        max_length=100,
        blank=True
    )

    payment_status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default='PENDING'
    )

    payment_date = models.DateTimeField(
        null=True,
        blank=True
    )

    remarks = models.TextField(
        blank=True
    )

    def __str__(self):
        return f"Buyer Payment #{self.payment_id}"
