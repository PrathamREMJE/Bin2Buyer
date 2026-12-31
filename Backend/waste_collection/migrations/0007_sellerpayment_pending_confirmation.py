from django.db import migrations, models


def rename_pending_status(apps, schema_editor):
    SellerPayment = apps.get_model("waste_collection", "SellerPayment")
    SellerPayment.objects.using(schema_editor.connection.alias).filter(
        payment_status="PENDING"
    ).update(payment_status="PENDING_SELLER_CONFIRMATION")


def restore_pending_status(apps, schema_editor):
    SellerPayment = apps.get_model("waste_collection", "SellerPayment")
    SellerPayment.objects.using(schema_editor.connection.alias).filter(
        payment_status="PENDING_SELLER_CONFIRMATION"
    ).update(payment_status="PENDING")


class Migration(migrations.Migration):

    dependencies = [
        ("waste_collection", "0006_archive_legacy_pickup_driver_assignments"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sellerpayment",
            name="payment_status",
            field=models.CharField(
                choices=[
                    ("PENDING_SELLER_CONFIRMATION", "Awaiting Your Confirmation"),
                    ("PAID", "Received by seller"),
                    ("FAILED", "Failed"),
                    ("DISPUTED", "Disputed — admin review required"),
                ],
                default="PENDING_SELLER_CONFIRMATION",
                max_length=32,
            ),
        ),
        migrations.RunPython(rename_pending_status, restore_pending_status),
    ]
