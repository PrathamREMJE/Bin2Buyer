
from django.db import models
from django.conf import settings
from django.core.exceptions import ValidationError


class BuyerOrder(models.Model):

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('READY_FOR_DRIVER', 'Available for Driver'),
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

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='reviewed_buyer_orders',
    )

    reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    rejection_reason = models.TextField(
        blank=True,
    )

    cancellation_reason = models.TextField(
        blank=True,
    )

    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='cancelled_buyer_orders',
    )

    cancelled_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        permissions = [
            ('review_buyer_order', 'Can review buyer orders'),
            ('assign_buyer_order_driver', 'Can assign drivers to buyer orders'),
        ]

    def __str__(self):
        return f"Order #{self.order_id}"


class BuyerOrderInventoryAllocation(models.Model):

    STATUS_CHOICES = [
        ('ALLOCATED', 'Allocated'),
        ('FULFILLED', 'Fulfilled'),
        ('RELEASED', 'Released'),
    ]

    allocation_id = models.AutoField(primary_key=True)

    order = models.ForeignKey(
        BuyerOrder,
        on_delete=models.PROTECT,
        related_name='inventory_allocations',
    )

    inventory = models.ForeignKey(
        'inventory.Inventory',
        on_delete=models.PROTECT,
        related_name='order_allocations',
    )

    allocated_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    fulfilled_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        default=0,
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='ALLOCATED',
    )

    allocated_at = models.DateTimeField(
        auto_now_add=True,
    )

    fulfilled_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    released_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_buyer_order_allocations',
    )

    release_reason = models.TextField(
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('order', 'inventory'),
                name='uniq_buyer_order_inventory_allocation',
            ),
            models.CheckConstraint(
                condition=models.Q(allocated_quantity__gt=0),
                name='buyer_order_allocation_quantity_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(fulfilled_quantity__gte=0) & models.Q(fulfilled_quantity__lte=models.F('allocated_quantity')),
                name='buyer_order_fulfilled_quantity_valid',
            ),
        ]
        indexes = [
            models.Index(
                fields=('order', 'status'),
                name='b2b_alloc_order_status_idx',
            ),
            models.Index(
                fields=('inventory', 'status'),
                name='b2b_alloc_inventory_status_idx',
            ),
        ]

    def clean(self):
        super().clean()
        if self.order_id and self.inventory_id:
            order_rate_id = self.order.rate_id
            inventory_rate_id = self.inventory.rate_id
            if order_rate_id != inventory_rate_id:
                raise ValidationError(
                    "Allocation inventory rate must match the buyer order rate."
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"Allocation #{self.allocation_id}"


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

    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='inspected_deliveries',
    )

    inspected_at = models.DateTimeField(null=True, blank=True)


class DeliveryEvent(models.Model):
    """Append-only audit trail for assignment and inspection decisions."""

    delivery = models.ForeignKey(Delivery, on_delete=models.PROTECT, related_name='events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    event_type = models.CharField(max_length=40)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Delivery #{self.delivery_id}"


class BuyerPayment(models.Model):

    METHOD_CHOICES = [
        ('CASH', 'Cash'),
        ('UPI', 'UPI'),
        ('BANK', 'Bank Transfer'),
        ('RAZORPAY', 'Razorpay'),
    ]

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('PENDING_BUYER_CONFIRMATION', 'Awaiting Buyer Confirmation'),
        ('PAID', 'Paid'),
        ('FAILED', 'Failed'),
        ('DISPUTED', 'Payment Issue Reported'),
    ]

    payment_id = models.AutoField(primary_key=True)

    order = models.ForeignKey(
        BuyerOrder,
        on_delete=models.PROTECT,
        related_name='payments'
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

    collected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='collected_buyer_payments',
    )

    submitted_at = models.DateTimeField(null=True, blank=True)

    buyer_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='confirmed_buyer_payments',
    )

    buyer_confirmed_at = models.DateTimeField(null=True, blank=True)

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

    razorpay_order_id = models.CharField(max_length=100, blank=True, default='')

    razorpay_payment_id = models.CharField(max_length=100, blank=True, default='')

    razorpay_method = models.CharField(max_length=40, blank=True, default='')

    currency = models.CharField(max_length=3, default='INR')

    signature_verified = models.BooleanField(default=False)

    payment_status = models.CharField(
        max_length=32,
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

    payment_proof = models.ImageField(
        upload_to='buyer_payment_proofs/',
        null=True,
        blank=True,
    )

    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='verified_buyer_payments',
    )

    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        permissions = [
            ('verify_buyer_payment', 'Can verify buyer payments'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=('order',), condition=models.Q(payment_status__in=('PENDING', 'PENDING_BUYER_CONFIRMATION', 'DISPUTED')),
                name='uniq_active_buyer_payment_per_order',
            ),
            models.UniqueConstraint(
                fields=('order',), condition=models.Q(payment_status='PAID'),
                name='uniq_paid_buyer_payment_per_order',
            ),
            models.UniqueConstraint(
                fields=('razorpay_order_id',), condition=~models.Q(razorpay_order_id=''),
                name='uniq_buyer_payment_razorpay_order',
            ),
            models.UniqueConstraint(
                fields=('razorpay_payment_id',), condition=~models.Q(razorpay_payment_id=''),
                name='uniq_buyer_payment_razorpay_payment',
            ),
        ]

    def __str__(self):
        return f"Buyer Payment #{self.payment_id}"


class RazorpayWebhookEvent(models.Model):
    event_id = models.CharField(max_length=100, unique=True)
    event_type = models.CharField(max_length=80)
    payment = models.ForeignKey(
        BuyerPayment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='razorpay_webhook_events',
    )
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('received_at', 'pk')

    def __str__(self):
        return f"Razorpay event {self.event_type} ({self.event_id})"
