"""Agent operation intent and reconciliation schema (C6b).

Revision ID: 0006_agent_operation_intent
Revises: 0005_agent_lifecycle_persistence
Create Date: 2026-12-28

Additive C6b schema for the durable operation-intent and evidence-based
reconciliation contract in
``docs/adr/0010-agent-operation-intent-reconciliation.md``. It creates the
operation-intent table and its append-only sanitized audit log. No prompt,
command, card text, output, credential, or secret columns exist.

SQLite review notes:

- The DDL mirrors ``database.initialize_database()`` so the fresh bootstrap
  schema and the migrated schema stay signature-identical.
- Existing revisions, tables, rows, and counters are untouched. Downgrade
  drops only the new indexes/tables.

PostgreSQL review notes:

- Identifier and timestamp columns render BIGINT (matching SQLite's 64-bit
  INTEGER semantics).
- Both indexes are valid on SQLite and PostgreSQL; the partial unique index is
  created with dialect-specific ``WHERE`` predicates.
- Online PostgreSQL migrations remain disabled; operators apply the reviewed
  offline SQL.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_agent_operation_intent"
down_revision: str | Sequence[str] | None = "0005_agent_lifecycle_persistence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BIG_INTEGER = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

_OPERATION_TYPES = (
    "'prepare_isolation', "
    "'run_tests', "
    "'commit_branch', "
    "'run_agent', "
    "'push_branch', "
    "'create_pull_request', "
    "'cleanup'"
)

_INTENT_STATES = (
    "'recorded_not_dispatched', "
    "'side_effect_may_have_started', "
    "'confirmed_succeeded', "
    "'confirmed_failed', "
    "'ambiguous', "
    "'requires_reconciliation'"
)

_AUDIT_EVENTS = (
    "'agent_operation.intent.created', "
    "'agent_operation.dispatch.started', "
    "'agent_operation.outcome.recorded', "
    "'agent_operation.reconciliation.required', "
    "'agent_operation.reconciled'"
)

_IDEMPOTENCY_INDEX = "ux_agent_run_operation_intents_idempotency"
_EVENT_ID_INDEX = "ux_agent_run_operation_intent_events_event_id"
_EVENT_ID_PREDICATE = sa.text("event_id IS NOT NULL")


def upgrade() -> None:
    op.create_table(
        "agent_run_operation_intents",
        sa.Column("operation_id", sa.Text(), nullable=False, primary_key=True),
        sa.Column("run_id", BIG_INTEGER, nullable=False),
        sa.Column("operation_type", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column(
            "fingerprint_version",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'sha256-v1'"),
        ),
        sa.Column("request_fingerprint", sa.Text(), nullable=False),
        sa.Column("worker_id", sa.Text(), nullable=False),
        sa.Column("fencing_token", BIG_INTEGER, nullable=False),
        sa.Column("lifecycle_version", BIG_INTEGER, nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column(
            "version",
            BIG_INTEGER,
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("external_operation_id", sa.Text(), nullable=True),
        sa.Column("reconciliation_reason", sa.Text(), nullable=True),
        sa.Column(
            "reconciliation_metadata",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("dispatch_started_at", BIG_INTEGER, nullable=True),
        sa.Column("completed_at", BIG_INTEGER, nullable=True),
        sa.Column("created_at", BIG_INTEGER, nullable=False),
        sa.Column("updated_at", BIG_INTEGER, nullable=False),
        sa.CheckConstraint("length(operation_id) BETWEEN 1 AND 128"),
        sa.CheckConstraint(f"operation_type IN ({_OPERATION_TYPES})"),
        sa.CheckConstraint(
            "length(idempotency_key) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint("fingerprint_version = 'sha256-v1'"),
        sa.CheckConstraint("length(request_fingerprint) = 64"),
        sa.CheckConstraint("length(worker_id) BETWEEN 1 AND 128"),
        sa.CheckConstraint("fencing_token > 0"),
        sa.CheckConstraint("lifecycle_version >= 0"),
        sa.CheckConstraint(f"state IN ({_INTENT_STATES})"),
        sa.CheckConstraint("version >= 1"),
        sa.CheckConstraint(
            "external_operation_id IS NULL OR "
            "length(external_operation_id) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint(
            "reconciliation_reason IS NULL OR "
            "length(reconciliation_reason) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint("length(reconciliation_metadata) <= 1024"),
        sa.CheckConstraint(
            "dispatch_started_at IS NULL OR dispatch_started_at >= 0"
        ),
        sa.CheckConstraint("completed_at IS NULL OR completed_at >= 0"),
        sa.CheckConstraint("created_at >= 0"),
        sa.CheckConstraint("updated_at >= 0"),
        sa.CheckConstraint(
            "completed_at IS NULL OR dispatch_started_at IS NOT NULL"
        ),
        sa.CheckConstraint(
            "(state IN ('confirmed_succeeded', 'confirmed_failed') "
            "AND completed_at IS NOT NULL) OR "
            "(state NOT IN ('confirmed_succeeded', 'confirmed_failed') "
            "AND completed_at IS NULL)"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["agent_run_lifecycle.run_id"],
        ),
    )

    op.create_index(
        _IDEMPOTENCY_INDEX,
        "agent_run_operation_intents",
        ["run_id", "idempotency_key"],
        unique=True,
    )

    op.create_table(
        "agent_run_operation_intent_events",
        sa.Column("operation_id", sa.Text(), nullable=False),
        sa.Column("event_seq", BIG_INTEGER, nullable=False),
        sa.Column("event_id", sa.Text(), nullable=True),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("from_state", sa.Text(), nullable=True),
        sa.Column("to_state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_id", BIG_INTEGER, nullable=True),
        sa.Column("worker_id", sa.Text(), nullable=True),
        sa.Column("fencing_token", BIG_INTEGER, nullable=True),
        sa.Column("lifecycle_version", BIG_INTEGER, nullable=True),
        sa.Column("version", BIG_INTEGER, nullable=False),
        sa.Column("external_operation_id", sa.Text(), nullable=True),
        sa.Column(
            "metadata",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("created_at", BIG_INTEGER, nullable=False),
        sa.CheckConstraint("event_seq >= 1"),
        sa.CheckConstraint(
            "event_id IS NULL OR length(event_id) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint(f"event IN ({_AUDIT_EVENTS})"),
        sa.CheckConstraint(
            f"from_state IS NULL OR from_state IN ({_INTENT_STATES})"
        ),
        sa.CheckConstraint(f"to_state IN ({_INTENT_STATES})"),
        sa.CheckConstraint(
            "reason IS NULL OR length(reason) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint(
            "actor_kind IN ('worker', 'human', 'recovery')"
        ),
        sa.CheckConstraint(
            "worker_id IS NULL OR length(worker_id) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint(
            "fencing_token IS NULL OR fencing_token > 0"
        ),
        sa.CheckConstraint(
            "lifecycle_version IS NULL OR lifecycle_version >= 0"
        ),
        sa.CheckConstraint("version >= 1"),
        sa.CheckConstraint(
            "external_operation_id IS NULL OR "
            "length(external_operation_id) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint("length(metadata) <= 1024"),
        sa.CheckConstraint("created_at >= 0"),
        sa.PrimaryKeyConstraint("operation_id", "event_seq"),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["agent_run_operation_intents.operation_id"],
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
    )

    op.create_index(
        _EVENT_ID_INDEX,
        "agent_run_operation_intent_events",
        ["operation_id", "event_id"],
        unique=True,
        sqlite_where=_EVENT_ID_PREDICATE,
        postgresql_where=_EVENT_ID_PREDICATE,
    )


def downgrade() -> None:
    op.drop_index(
        _EVENT_ID_INDEX,
        table_name="agent_run_operation_intent_events",
    )
    op.drop_index(
        _IDEMPOTENCY_INDEX,
        table_name="agent_run_operation_intents",
    )
    op.drop_table("agent_run_operation_intent_events")
    op.drop_table("agent_run_operation_intents")
