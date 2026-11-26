"""RepairAuditLogsTable Migration.

The first run of 2026_10_18_000100 half-failed: a Blueprint method that does not
exist raised inside `with schema.create(...)`, whose exit still ran the CREATE.
That left audit_logs with no foreign key, no indexes, and a NOT NULL created_at
with no default, so every AuditLog.record() insert died with MySQL 1364 and the
best-effort except swallowed it. The trail stayed empty.

000100 is corrected now but a recorded migration never runs again, and it returns
early when the table exists, so databases built by the broken run (and copies of
them) need this. Idempotent: each piece is added only where THIS database lacks
it. Sorted before 2026_11_09_000200, which refuses to run while newsletter data
remains and would otherwise stop `craft migrate` before reaching this.
"""

from masoniteorm.migrations import Migration
from masoniteorm.query import QueryBuilder

# Same names the create migration generates.
INDEXES = {
    "audit_logs_action_index": "action",
    "audit_logs_actor_id_index": "actor_id",
    "audit_logs_created_at_index": "created_at",
}


class RepairAuditLogsTable(Migration):
    def up(self):
        """
        Run the migrations.
        """
        if not self.schema.has_table("audit_logs"):
            return

        builder = QueryBuilder(connection=self.schema.connection)

        default = builder.statement(
            "SELECT COUNT(*) AS n FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = 'audit_logs' "
            "AND column_name = 'created_at' AND column_default IS NOT NULL"
        )
        if not int(default[0]["n"]):
            builder.statement(
                "ALTER TABLE `audit_logs` MODIFY `created_at` TIMESTAMP NOT NULL "
                "DEFAULT CURRENT_TIMESTAMP"
            )

        # Aliased: MySQL 8 returns information_schema column names in upper case.
        rows = builder.statement(
            "SELECT DISTINCT index_name AS name FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = 'audit_logs'"
        )
        present = {row["name"] for row in rows or []}
        for name, column in INDEXES.items():
            if name not in present:
                builder.statement(f"CREATE INDEX {name} ON `audit_logs`(`{column}`)")

        # After the indexes, so the key uses audit_logs_actor_id_index instead of
        # MySQL creating a second index of its own.
        foreign = builder.statement(
            "SELECT COUNT(*) AS n FROM information_schema.key_column_usage "
            "WHERE table_schema = DATABASE() AND table_name = 'audit_logs' "
            "AND column_name = 'actor_id' AND referenced_table_name = 'users'"
        )
        if not int(foreign[0]["n"]):
            builder.statement(
                "ALTER TABLE `audit_logs` ADD CONSTRAINT audit_logs_actor_id_foreign "
                "FOREIGN KEY (`actor_id`) REFERENCES `users`(`id`) ON DELETE SET NULL"
            )

    def down(self):
        """
        Revert the migrations.
        """
        # Undoing this would only put the broken table back; 2026_10_18_000100
        # owns the table and drops it on its own rollback.
        pass
