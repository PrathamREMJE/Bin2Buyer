from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("waste_collection", "0005_pickupdriverassignment_sellerpayment_lifecycle"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                # Preserve any data created by 0005 while removing this table from
                # the active application schema and ORM state.
                migrations.AlterModelTable(
                    name="pickupdriverassignment",
                    table="waste_collection_pickupdriverassignment_archive",
                ),
            ],
            state_operations=[
                migrations.DeleteModel(name="PickupDriverAssignment"),
            ],
        ),
    ]
