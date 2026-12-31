import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def backfill_driver_assignments(apps, schema_editor):
    PickupRequest = apps.get_model("waste_collection", "PickupRequest")
    PickupDriverAssignment = apps.get_model("waste_collection", "PickupDriverAssignment")
    alias = schema_editor.connection.alias
    legacy_rows = PickupRequest.objects.using(alias).exclude(assigned_driver_id=None)
    for pickup in legacy_rows.iterator():
        PickupDriverAssignment.objects.using(alias).get_or_create(
            pickup_request_id=pickup.pk,
            driver_id=pickup.assigned_driver_id,
            defaults={"status": "ACTIVE"},
        )
        if pickup.request_status == "ASSIGNED" and pickup.workers_required > 1:
            PickupRequest.objects.using(alias).filter(pk=pickup.pk).update(request_status="PENDING")


class Migration(migrations.Migration):
    dependencies = [
        ("waste_collection", "0004_alter_collection_options_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PickupDriverAssignment",
            fields=[
                ("assignment_id", models.AutoField(primary_key=True, serialize=False)),
                ("status", models.CharField(choices=[("ACTIVE", "Active"), ("RELEASED", "Released")], default="ACTIVE", max_length=12)),
                ("assigned_at", models.DateTimeField(auto_now_add=True)),
                ("released_at", models.DateTimeField(blank=True, null=True)),
                ("driver", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pickup_driver_assignments", to=settings.AUTH_USER_MODEL)),
                ("pickup_request", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="driver_assignments", to="waste_collection.pickuprequest")),
            ],
        ),
        migrations.AddConstraint(
            model_name="pickupdriverassignment",
            constraint=models.UniqueConstraint(fields=("pickup_request", "driver"), name="uniq_pickup_driver_assignment"),
        ),
        migrations.AddIndex(
            model_name="pickupdriverassignment",
            index=models.Index(fields=["pickup_request", "status"], name="pickup_driver_status_idx"),
        ),
        migrations.RunPython(backfill_driver_assignments, migrations.RunPython.noop),
        migrations.AddField(
            model_name="sellerpayment",
            name="submitted_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="submitted_seller_payments", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="sellerpayment",
            name="submitted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="sellerpayment",
            name="seller_confirmed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="sellerpayment",
            name="payment_status",
            field=models.CharField(choices=[("PENDING", "Awaiting seller confirmation"), ("PAID", "Received by seller"), ("FAILED", "Failed"), ("DISPUTED", "Disputed — admin review required")], default="PENDING", max_length=10),
        ),
    ]
