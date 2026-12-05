from django.db import models


class BuyerOrganization(models.Model):

    organization_id = models.AutoField(primary_key=True)

    company_name = models.CharField(max_length=150)

    company_email = models.EmailField(max_length=254)

    company_phone = models.CharField(max_length=20)

    company_address = models.CharField(max_length=255)

    business_type = models.CharField(max_length=100)

    registration_number = models.CharField(
        max_length=50,
        blank=True
    )

    status = models.CharField(
        max_length=20,
        default='ACTIVE'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.company_name