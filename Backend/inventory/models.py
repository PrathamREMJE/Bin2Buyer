
from django.db import models


class Inventory(models.Model):

    inventory_id = models.AutoField(primary_key=True)

    collection = models.OneToOneField(
        'waste_collection.Collection',
        on_delete=models.PROTECT,
        related_name='inventory_batch'
    )

    rate = models.ForeignKey(
        'materials.MaterialRate',
        on_delete=models.PROTECT,
        related_name='inventory_batches'
    )

    available_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        default=0
    )

    reserved_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        default=0,
    )

    last_updated = models.DateTimeField(
        auto_now=True
    )

    def __str__(self):
        return (
            f"{self.rate.material.material_name} "
            f"- Grade {self.rate.quality_grade}"
        )

    class Meta:
        verbose_name = "Inventory"
        verbose_name_plural = "Inventory"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(available_quantity__gte=0),
                name="inventory_available_quantity_nonnegative",
            ),
            models.CheckConstraint(
                condition=models.Q(reserved_quantity__gte=0),
                name="inventory_reserved_quantity_nonnegative",
            ),
        ]
