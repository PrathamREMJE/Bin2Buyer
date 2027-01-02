from django.core.management import call_command
from django.db import connections
from django.test.runner import DiscoverRunner


LEGACY_PICKUP_ASSIGNMENT_ARCHIVE = "waste_collection_pickupdriverassignment_archive"
PICKUP_REQUEST_TABLE = "waste_collection_pickuprequest"


class ArchiveAwareDiscoverRunner(DiscoverRunner):
    """Include the retained legacy table in test-database flush statements.

    Migration 0006 moves PickupDriverAssignment out of Django's model state but
    preserves its table and foreign key for historical data. Django's normal
    flush only knows current model-state tables, so PostgreSQL refuses to
    truncate PickupRequest while the archive table still references it. During
    tests only, truncate the archive table in the same statement. The FK stays
    enabled and production databases are never targeted by this cleanup path.
    """

    def setup_databases(self, **kwargs):
        test_database_names = {
            alias: connections[alias].creation._get_test_db_name()
            for alias in connections
        }
        database_config = super().setup_databases(**kwargs)

        for alias in connections:
            connection = connections[alias]
            test_database_name = test_database_names[alias]
            if connection.settings_dict["NAME"] != test_database_name:
                continue
            if not connection.introspection.table_names():
                continue

            original_sql_flush = connection.ops.sql_flush
            archive_table_exists = LEGACY_PICKUP_ASSIGNMENT_ARCHIVE in set(
                connection.introspection.table_names()
            )

            def test_database_sql_flush(
                style,
                tables,
                *,
                reset_sequences=False,
                allow_cascade=False,
                _original=original_sql_flush,
                _archive_exists=archive_table_exists,
            ):
                tables = list(tables)
                # The archived table has foreign keys to both PickupRequest and
                # User. Include it whenever a flush includes either referenced
                # table; Django's model-state table list cannot see this legacy
                # table, so PostgreSQL otherwise rejects the TRUNCATE.
                if _archive_exists and any(
                    table in tables
                    for table in (PICKUP_REQUEST_TABLE, "accounts_user")
                ):
                    tables.append(LEGACY_PICKUP_ASSIGNMENT_ARCHIVE)
                tables = list(dict.fromkeys(tables))
                return _original(
                    style,
                    tables,
                    reset_sequences=reset_sequences,
                    allow_cascade=allow_cascade,
                )

            connection.ops.sql_flush = test_database_sql_flush
            # --keepdb retains database contents after an interrupted run. Start
            # every invocation from a clean test database with sequence reset.
            call_command(
                "flush",
                database=alias,
                verbosity=0,
                interactive=False,
                reset_sequences=True,
            )

        return database_config
