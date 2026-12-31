
from django.db import models
from django.conf import settings


class PickupRequest(models.Model):

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('ASSIGNED', 'Assigned'),
        ('IN_PROGRESS', 'In Progress'),
        ('COMPLETED', 'Completed'),
        ('CANCELLED', 'Cancelled'),
        ('REJECTED', 'Rejected'),
    ]

    request_id = models.AutoField(primary_key=True)

    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='pickup_requests'
    )

    material = models.ForeignKey(
        'materials.Material',
        on_delete=models.PROTECT,
        related_name='pickup_requests'
    )

    estimated_weight = models.DecimalField(
        max_digits=10,
        decimal_places=3
    )

    waste_photo = models.ImageField(
        upload_to='pickup_photos/'
    )

    pickup_address = models.CharField(
        max_length=255
    )

    preferred_date = models.DateField()

    preferred_time = models.TimeField(
        null=True,
        blank=True
    )

    workers_required = models.PositiveSmallIntegerField(
        default=1
    )

    assigned_driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_pickups'
    )

    request_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='PENDING'
    )

    instructions = models.TextField(
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"Request #{self.request_id}"

class Collection(models.Model):

    OFFER_STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('ACCEPTED', 'Accepted'),
        ('DECLINED', 'Declined'),
    ]

    WAREHOUSE_STATUS_CHOICES = [
        ('PENDING', 'Pending Verification'),
        ('VERIFIED', 'Verified'),
        ('REJECTED', 'Rejected'),
    ]

    COLLECTION_STATUS_CHOICES = [
        ('INSPECTED', 'Inspected'),
        ('OFFER_PENDING', 'Offer Pending'),
        ('ACCEPTED', 'Offer Accepted'),
        ('DECLINED', 'Offer Declined'),
        ('COLLECTED', 'Collected'),
        ('REJECTED', 'Rejected'),
        ('WAREHOUSE_PENDING', 'Warehouse Verification Pending'),
        ('COMPLETED', 'Completed'),
    ]

    collection_id = models.AutoField(primary_key=True)

    request = models.OneToOneField(
        PickupRequest,
        on_delete=models.PROTECT,
        related_name='collection'
    )

    driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='collections'
    )

    rate = models.ForeignKey(
        'materials.MaterialRate',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='collections'
    )

    actual_weight = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True
    )

    quality_grade = models.CharField(
        max_length=10,
        blank=True
    )

    purchase_rate = models.DecimalField(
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

    rejection_reason = models.TextField(
        blank=True
    )

    inspection_photo = models.ImageField(
        upload_to='inspection_photos/',
        null=True,
        blank=True
    )

    seller_offer_status = models.CharField(
        max_length=15,
        choices=OFFER_STATUS_CHOICES,
        default='PENDING'
    )

    warehouse_verification_status = models.CharField(
        max_length=15,
        choices=WAREHOUSE_STATUS_CHOICES,
        default='PENDING'
    )

    warehouse_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='warehouse_reviewed_collections'
    )

    warehouse_reviewed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    warehouse_rejection_reason = models.TextField(
        blank=True
    )

    collection_status = models.CharField(
        max_length=30,
        choices=COLLECTION_STATUS_CHOICES,
        default='INSPECTED'
    )

    collection_date = models.DateTimeField(
        null=True,
        blank=True
    )

    receipt_number = models.CharField(
        max_length=50,
        unique=True,
        null=True,
        blank=True
    )

    class Meta:
        permissions = [
            ('verify_warehouse_collection', 'Can verify warehouse collections'),
        ]

    def __str__(self):
        return f"Collection #{self.collection_id}"


class SellerPayment(models.Model):

    PAYMENT_METHOD_CHOICES = [
        ('CASH', 'Cash'),
        ('UPI', 'UPI'),
    ]

    PAYMENT_STATUS_CHOICES = [
        ('PENDING_SELLER_CONFIRMATION', 'Awaiting Your Confirmation'),
        ('PAID', 'Received by seller'),
        ('FAILED', 'Failed'),
        ('DISPUTED', 'Disputed — admin review required'),
    ]

    payment_id = models.AutoField(primary_key=True)

    collection = models.OneToOneField(
        Collection,
        on_delete=models.PROTECT,
        related_name='seller_payment'
    )

    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='seller_payments'
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2
    )

    payment_method = models.CharField(
        max_length=10,
        choices=PAYMENT_METHOD_CHOICES
    )

    transaction_reference = models.CharField(
        max_length=100,
        blank=True
    )

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='submitted_seller_payments',
    )

    submitted_at = models.DateTimeField(null=True, blank=True)

    payment_status = models.CharField(
        max_length=32,
        choices=PAYMENT_STATUS_CHOICES,
        default='PENDING_SELLER_CONFIRMATION'
    )

    payment_date = models.DateTimeField(
        null=True,
        blank=True
    )

    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='verified_seller_payments',
    )

    verified_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    seller_confirmed_at = models.DateTimeField(null=True, blank=True)

    remarks = models.TextField(
        blank=True
    )

    def __str__(self):
        return f"Seller Payment #{self.payment_id}"
