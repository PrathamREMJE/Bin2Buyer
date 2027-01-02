from decimal import Decimal

from django.db import migrations, models


def populate_reserved_quantity(apps, schema_editor):
    Inventory = apps.get_model("inventory", "Inventory")
    Allocation = apps.get_model("orders", "BuyerOrderInventoryAllocation")
    database = schema_editor.connection.alias
    totals = {}
    rows = (
        Allocation.objects.using(database)
        .filter(status="ALLOCATED")
        .values_list("inventory_id", "allocated_quantity")
        .iterator()
    )
    for inventory_id, quantity in rows:
        totals[inventory_id] = totals.get(inventory_id, Decimal("0")) + quantity
    for inventory_id, quantity in totals.items():
        Inventory.objects.using(database).filter(pk=inventory_id).update(
            reserved_quantity=quantity,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0005_inventory_inventory_available_quantity_nonnegative"),
        ("orders", "0006_alter_buyerorder_order_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="inventory",
            name="reserved_quantity",
            field=models.DecimalField(decimal_places=3, default=0, max_digits=12),
        ),
        migrations.RunPython(populate_reserved_quantity, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="inventory",
            constraint=models.CheckConstraint(
                condition=models.Q(reserved_quantity__gte=0),
                name="inventory_reserved_quantity_nonnegative",
            ),
        ),
    ]
