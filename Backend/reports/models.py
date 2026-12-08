
from django.db import models
from django.conf import settings


class Reports(models.Model):

    REPORT_TYPE_CHOICES = [
        ('COLLECTION', 'Waste Collection Report'),
        ('SELLER_PAYMENT', 'Seller Payment Report'),
        ('BUYER_SALES', 'Buyer Sales Report'),
        ('INVENTORY', 'Inventory Report'),
        ('DRIVER', 'Driver Performance Report'),
        ('CUSTOM', 'Custom Report'),
    ]

    report_id = models.AutoField(primary_key=True)

    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='generated_reports'
    )

    organization = models.ForeignKey(
        'organizations.BuyerOrganization',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reports'
    )

    report_type = models.CharField(
        max_length=30,
        choices=REPORT_TYPE_CHOICES
    )

    start_date = models.DateField()

    end_date = models.DateField()

    generated_at = models.DateTimeField(
        auto_now_add=True
    )

    file = models.FileField(
        upload_to='reports/',
        null=True,
        blank=True
    )

    remarks = models.TextField(
        blank=True
    )

    def __str__(self):
        return f"Report #{self.report_id} - {self.report_type}"

    class Meta:
        verbose_name = "Report"
        verbose_name_plural = "Reports"
        ordering = ['-generated_at']
