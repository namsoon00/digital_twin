"""Explicit online migration for relation receipt lookups; never run at startup."""

from .mysql_schema_tuning import MySQLColumnDefinition, MySQLIndexDefinition, mysql_index_exists


TABLE = "notification_delivery_attempts"
INDEX = MySQLIndexDefinition(
    TABLE, "idx_notification_delivery_relation_scope",
    "`receipt_account_id`, `receipt_relation_symbol`, `receipt_relation_world`, `status`, `completed_at`, `attempt_id`",
)
COLUMNS = tuple(
    MySQLColumnDefinition(
        TABLE, name,
        f"VARCHAR({width}) GENERATED ALWAYS AS (LEFT(IF(JSON_VALID(metadata_json),"
        f"JSON_UNQUOTE(JSON_EXTRACT(metadata_json,'$.relationChangeSnapshot.{path}')),NULL),{width})) VIRTUAL",
    )
    for name, path, width in (
        ("receipt_relation_symbol", "symbol", 64),
        ("receipt_relation_world", "worldId", 128),
    )
)


def install_relation_receipt_index(connection):
    """Use a dedicated non-pooled session. Never wait indefinitely or copy the table."""
    lock = connection.execute("SELECT GET_LOCK(CONCAT('orbit-relation-index:',LEFT(SHA2(DATABASE(),256),40)),0) AS acquired").fetchone()
    if not lock or lock["acquired"] != 1:
        raise RuntimeError("Relation receipt index migration is already running")
    try:
        connection.execute("SET SESSION lock_wait_timeout=2")
        if mysql_index_exists(connection, TABLE, INDEX.name):
            return "already-installed"
        for column in COLUMNS:
            exists = connection.execute(
                "SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME=%s",
                (TABLE, column.name),
            ).fetchone()
            if not exists:
                connection.execute(column.alter_sql() + ", ALGORITHM=INPLACE, LOCK=NONE")
        connection.execute(INDEX.alter_sql() + ", ALGORITHM=INPLACE, LOCK=NONE")
        if not mysql_index_exists(connection, TABLE, INDEX.name):
            raise RuntimeError("Relation receipt index was not verified")
        return "installed"
    finally:
        connection.execute("SELECT RELEASE_LOCK(CONCAT('orbit-relation-index:',LEFT(SHA2(DATABASE(),256),40)))")


def main():
    import argparse
    from .mysql_operational_connection import MySQLConnectionProxy, MySQLOperationalConnection
    from .settings import runtime_settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Explicitly install the optional index in the configured database")
    args = parser.parse_args()
    if not args.apply:
        print("Plan only: add optional virtual columns and index online; use --apply in a maintenance window.")
        return
    settings = runtime_settings(fast_operational_read=True)
    settings.update(_skipOperationalSchemaBootstrap="true", _runOperationalHistoryRetentionOnInit="false",
                    mysqlOperationTimeoutSeconds="120")
    database = MySQLOperationalConnection(settings)
    with MySQLConnectionProxy(database.raw_connection()) as connection:
        print(install_relation_receipt_index(connection))


if __name__ == "__main__":
    main()
