from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("materials", "0004_materialrate_purchase_rate_positive"),
    ]

    operations = [
        migrations.AddField(
            model_name="material",
            name="category",
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name="material",
            name="image",
            field=models.ImageField(blank=True, null=True, upload_to="material_images/"),
        ),
    ]
