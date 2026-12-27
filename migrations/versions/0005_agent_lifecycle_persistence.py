"""Agent execution lifecycle persistence schema (C5b).

Revision ID: 0005_agent_lifecycle_persistence
Revises: 0004_agent_runs
Create Date: 2026-12-27

Additive C5b schema for the lifecycle persistence contract in
``docs/adr/0009-agent-execution-lifecycle-persistence.md``. It creates one
canonical ``agent_run_lifecycle`` row per run and the append-only sanitized
``agent_run_lifecycle_transitions`` audit log with a partial unique idempotency
index on ``(run_id, transition_id)``. No prompt, command, card text, output,
credential, or secret columns exist.

SQLite review notes:

- The DDL mirrors ``database.initialize_database()`` so the fresh bootstrap
  schema and the migrated schema stay signature-identical (pinned by
  ``tests/test_alembic_schema.py`` and the C5b persistence tests).
- Existing revisions, tables, rows, and counters are untouched. Downgrade
  drops only the new index/tables; no lifecycle data is inferred from card or
  claim state.

PostgreSQL review notes:

- Identifier and timestamp columns render BIGINT (matching SQLite's 64-bit
  INTEGER semantics) and are not BIGSERIAL because the application uses the
  existing ``agent_runs`` key space; booleans render INTEGER as in C1d.
- The partial unique index is valid on SQLite and PostgreSQL and is created
  with dialect-specific ``WHERE`` predicates.
- Online PostgreSQL migrations remain disabled; operators apply the reviewed
  offline SQL.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_agent_lifecycle_persistence"
down_revision: str | Sequence[str] | None = "0004_agent_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite renders INTEGER and stores 64-bit values; PostgreSQL renders BIGINT.
BIG_INTEGER = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

_LIFECYCLE_STATES = (
    "'claimed', "
    "'preparing', "
    "'prepared', "
    "'running', "
    "'testing', "
    "'delivery_pending', "
    "'delivered', "
    "'failed', "
    "'cancelled', "
    "'timed_out'"
)

_LIFECYCLE_EVENTS = (
    "'agent_run.lifecycle.created', "
    "'agent_run.lifecycle.transitioned', "
    "'agent_run.lifecycle.recovered', "
    "'agent_run.lifecycle.reconciliation_required'"
)

_IDEMPOTENCY_INDEX = "ux_agent_run_lifecycle_transitions_idempotency"
_IDEMPOTENCY_PREDICATE = sa.text("transition_id IS NOT NULL")


def upgrade() -> None:
    op.create_table(
        "agent_run_lifecycle",
        sa.Column(
            "run_id",
            BIG_INTEGER,
            nullable=False,
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("card_id", BIG_INTEGER, nullable=False),
        sa.Column("agent_id", BIG_INTEGER, nullable=False),
        sa.Column("worker_id", sa.Text(), nullable=False),
        sa.Column("fencing_token", BIG_INTEGER, nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column(
            "transition_seq",
            BIG_INTEGER,
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("last_transition_id", sa.Text(), nullable=True),
        sa.Column("last_reason", sa.Text(), nullable=True),
        sa.Column(
            "requires_reconciliation",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("recovery_required_at", BIG_INTEGER, nullable=True),
        sa.Column("recovered_at", BIG_INTEGER, nullable=True),
        sa.Column("created_at", BIG_INTEGER, nullable=False),
        sa.Column("updated_at", BIG_INTEGER, nullable=False),
        sa.CheckConstraint("length(worker_id) BETWEEN 1 AND 128"),
        sa.CheckConstraint("fencing_token > 0"),
        sa.CheckConstraint(f"state IN ({_LIFECYCLE_STATES})"),
        sa.CheckConstraint("transition_seq >= 0"),
        sa.CheckConstraint(
            "last_transition_id IS NULL OR "
            "length(last_transition_id) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint(
            "last_reason IS NULL OR length(last_reason) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint("requires_reconciliation IN (0, 1)"),
        sa.CheckConstraint(
            "recovery_required_at IS NULL OR recovery_required_at >= 0"
        ),
        sa.CheckConstraint("recovered_at IS NULL OR recovered_at >= 0"),
        sa.CheckConstraint(
            "recovered_at IS NULL OR recovery_required_at IS NOT NULL"
        ),
        sa.CheckConstraint("created_at >= 0"),
        sa.CheckConstraint("updated_at >= 0"),
        sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"]),
        sa.ForeignKeyConstraint(["card_id"], ["cards.id"]),
        sa.ForeignKeyConstraint(["agent_id"], ["users.id"]),
    )

    op.create_table(
        "agent_run_lifecycle_transitions",
        sa.Column("run_id", BIG_INTEGER, nullable=False),
        sa.Column("transition_seq", BIG_INTEGER, nullable=False),
        sa.Column("transition_id", sa.Text(), nullable=True),
        sa.Column("from_state", sa.Text(), nullable=True),
        sa.Column("to_state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_id", BIG_INTEGER, nullable=True),
        sa.Column("worker_id", sa.Text(), nullable=True),
        sa.Column(
            "requires_reconciliation",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("created_at", BIG_INTEGER, nullable=False),
        sa.CheckConstraint("transition_seq >= 0"),
        sa.CheckConstraint(
            "transition_id IS NULL OR "
            "length(transition_id) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint(
            f"from_state IS NULL OR from_state IN ({_LIFECYCLE_STATES})"
        ),
        sa.CheckConstraint(f"to_state IN ({_LIFECYCLE_STATES})"),
        sa.CheckConstraint(
            "reason IS NULL OR length(reason) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint(f"event IN ({_LIFECYCLE_EVENTS})"),
        sa.CheckConstraint("actor_kind IN ('worker', 'human', 'recovery')"),
        sa.CheckConstraint(
            "worker_id IS NULL OR length(worker_id) BETWEEN 1 AND 128"
        ),
        sa.CheckConstraint("requires_reconciliation IN (0, 1)"),
        sa.CheckConstraint("created_at >= 0"),
        sa.PrimaryKeyConstraint("run_id", "transition_seq"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["agent_run_lifecycle.run_id"],
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
    )

    op.create_index(
        _IDEMPOTENCY_INDEX,
        "agent_run_lifecycle_transitions",
        ["run_id", "transition_id"],
        unique=True,
        sqlite_where=_IDEMPOTENCY_PREDICATE,
        postgresql_where=_IDEMPOTENCY_PREDICATE,
    )


def downgrade() -> None:
    op.drop_index(
        _IDEMPOTENCY_INDEX,
        table_name="agent_run_lifecycle_transitions",
    )
    op.drop_table("agent_run_lifecycle_transitions")
    op.drop_table("agent_run_lifecycle")
