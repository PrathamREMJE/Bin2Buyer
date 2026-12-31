from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("materials", "0003_materialrate_material_rate_selling_rate_positive"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="materialrate",
            constraint=models.CheckConstraint(
                condition=models.Q(purchase_rate__gt=0),
                name="material_rate_purchase_rate_positive",
            ),
        ),
    ]
