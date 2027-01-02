
from django.db import models
from django.core.exceptions import ValidationError


class Material(models.Model):

    material_id = models.AutoField(primary_key=True)

    material_name = models.CharField(
        max_length=100,
        unique=True
    )

    description = models.TextField(
        blank=True
    )

    category = models.CharField(
        max_length=100,
        blank=True,
    )

    image = models.ImageField(
        upload_to="material_images/",
        null=True,
        blank=True,
    )

    status = models.CharField(
        max_length=20,
        choices=[
            ('ACTIVE', 'Active'),
            ('INACTIVE', 'Inactive'),
        ],
        default='ACTIVE'
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return self.material_name


class MaterialRate(models.Model):

    QUALITY_CHOICES = [
        ('A', 'Grade A - Good Quality'),
        ('B', 'Grade B - Average Quality'),
        ('C', 'Grade C - Poor Quality'),
        ('REJECTED', 'Rejected'),
    ]

    STATUS_CHOICES = [
        ('ACTIVE', 'Active'),
        ('INACTIVE', 'Inactive'),
    ]

    rate_id = models.AutoField(primary_key=True)

    material = models.ForeignKey(
        Material,
        on_delete=models.PROTECT,
        related_name='rates'
    )

    quality_grade = models.CharField(
        max_length=10,
        choices=QUALITY_CHOICES
    )

    age_band = models.CharField(
        max_length=50,
        blank=True
    )

    quality_criteria = models.TextField()

    purchase_rate = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    selling_rate = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='ACTIVE'
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("material", "quality_grade"),
                condition=models.Q(status="ACTIVE"),
                name="uniq_active_material_rate_grade",
            ),
            models.CheckConstraint(
                condition=models.Q(purchase_rate__gt=0),
                name="material_rate_purchase_rate_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(selling_rate__gt=0),
                name="material_rate_selling_rate_positive",
            ),
        ]

    def clean(self):
        super().clean()
        if self.purchase_rate is not None and self.purchase_rate <= 0:
            raise ValidationError(
                {"purchase_rate": "Purchase rate must be greater than zero."}
            )
        if self.selling_rate is not None and self.selling_rate <= 0:
            raise ValidationError(
                {"selling_rate": "Selling rate must be greater than zero."}
            )

    def __str__(self):
        return f"{self.material.material_name} - Grade {self.quality_grade}"
