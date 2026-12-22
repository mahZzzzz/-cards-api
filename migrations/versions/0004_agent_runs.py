"""Agent Run persistence and atomic single-winner claim schema.

Revision ID: 0004_agent_runs
Revises: 0003_assignee_identity
Create Date: 2026-12-22

Additive C1d-1b schema for the minimal non-executable claim contract in
``docs/adr/0005-agent-run-persistence-claim.md``. It creates
``agent_runs`` and ``agent_run_events`` with foreign keys to the existing
cards/users tables, a globally unique idempotency key, and a partial unique
index enforcing at most one active (``claimed``) run per card. No prompt,
command, output, credential, or secret columns exist.

SQLite review notes:

- The DDL mirrors ``database.initialize_database()`` so the fresh bootstrap
  schema and the migrated schema stay signature-identical (pinned by
  ``tests/test_alembic_schema.py``).
- The partial unique index is valid on SQLite and PostgreSQL and is created
  with the dialect-specific ``WHERE`` clause.
- Existing rows, revisions, and counters are untouched. Downgrade drops only
  the two new tables, their index, and any agent-run counter rows.

PostgreSQL review notes:

- Identifier columns render BIGINT (matching SQLite's 64-bit INTEGER
  semantics) and are not BIGSERIAL because the application allocates IDs from
  the existing ``counters`` table.
- The offline stream contains no SQLite-only syntax (no ``rowid``,
  ``BEGIN IMMEDIATE``, or PRAGMAs). Online PostgreSQL migrations remain
  disabled; operators apply the reviewed offline SQL.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_agent_runs"
down_revision: str | Sequence[str] | None = "0003_assignee_identity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite renders INTEGER and stores 64-bit values; PostgreSQL renders BIGINT.
BIG_INTEGER = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

_AGENT_RUN_EVENT_NAMES = (
    "'agent_run.claim.accepted', "
    "'agent_run.claim.replayed', "
    "'agent_run.claim.conflict', "
    "'agent_run.claim.rejected', "
    "'agent_run.claim.recovered'"
)

_ACTIVE_CARD_INDEX = "ux_agent_runs_one_active_card"
_ACTIVE_CARD_PREDICATE = sa.text("claim_state = 'claimed'")


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column(
            "id",
            BIG_INTEGER,
            nullable=True,
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("card_id", BIG_INTEGER, nullable=False),
        sa.Column("agent_id", BIG_INTEGER, nullable=False),
        sa.Column("requested_by", BIG_INTEGER, nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False, unique=True),
        sa.Column(
            "claim_state",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'claimed'"),
        ),
        sa.Column("fencing_token", BIG_INTEGER, nullable=False),
        sa.Column("lease_expires_at", BIG_INTEGER, nullable=False),
        sa.Column("heartbeat_at", BIG_INTEGER, nullable=False),
        sa.Column("created_at", BIG_INTEGER, nullable=False),
        sa.Column("updated_at", BIG_INTEGER, nullable=False),
        sa.CheckConstraint(
            "claim_state IN ('claimed', 'expired', 'released')"
        ),
        sa.ForeignKeyConstraint(["card_id"], ["cards.id"]),
        sa.ForeignKeyConstraint(["agent_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"]),
    )

    op.create_table(
        "agent_run_events",
        sa.Column(
            "id",
            BIG_INTEGER,
            nullable=True,
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("run_id", BIG_INTEGER, nullable=True),
        sa.Column("card_id", BIG_INTEGER, nullable=False),
        sa.Column("agent_id", BIG_INTEGER, nullable=False),
        sa.Column("actor_id", BIG_INTEGER, nullable=True),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", BIG_INTEGER, nullable=False),
        sa.CheckConstraint(f"event IN ({_AGENT_RUN_EVENT_NAMES})"),
        sa.CheckConstraint("outcome IN ('success', 'failure')"),
        sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"]),
    )

    op.create_index(
        _ACTIVE_CARD_INDEX,
        "agent_runs",
        ["card_id"],
        unique=True,
        sqlite_where=_ACTIVE_CARD_PREDICATE,
        postgresql_where=_ACTIVE_CARD_PREDICATE,
    )


def downgrade() -> None:
    op.drop_index(_ACTIVE_CARD_INDEX, table_name="agent_runs")
    op.drop_table("agent_run_events")
    op.drop_table("agent_runs")
    op.execute(
        "DELETE FROM counters WHERE name IN ("
        "'next_agent_run_id', "
        "'next_agent_run_event_id', "
        "'agent_run_fencing_token')"
    )
