from django.db import migrations


def remove_archive_foreign_keys(apps, schema_editor):
    connection = schema_editor.connection
    table_name = "waste_collection_pickupdriverassignment_archive"

    # Safeguard: do nothing if the archive table does not exist.
    if table_name not in connection.introspection.table_names():
        return

    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(
            cursor,
            table_name,
        )

    # Archived rows retain their historical IDs, but must not block
    # deletion/truncation of active parent tables.
    for constraint_name, details in constraints.items():
        if details.get("foreign_key"):
            quoted_table = connection.ops.quote_name(table_name)
            quoted_constraint = connection.ops.quote_name(constraint_name)

            schema_editor.execute(
                f"ALTER TABLE {quoted_table} "
                f"DROP CONSTRAINT {quoted_constraint}"
            )


class Migration(migrations.Migration):

    dependencies = [
        ("waste_collection", "0007_sellerpayment_pending_confirmation"),
    ]

    operations = [
        migrations.RunPython(
            remove_archive_foreign_keys,
            migrations.RunPython.noop,
        ),
    ]
