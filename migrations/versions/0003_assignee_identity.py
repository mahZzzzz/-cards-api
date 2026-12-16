"""Identity-linked card assignment: cards.assignee_id FK to users.id.

Revision ID: 0003_assignee_identity
Revises: 0002_agent_role
Create Date: 2026-12-16

Batch B of the agent-identity work (instructor review of 9 December 2026,
Feature 3 "Assignment" gap: "The assignee is free text, not a user or an
agent"). This revision adds a nullable ``assignee_id`` column referencing
``users.id``; the legacy free-text ``assignee`` column is preserved and
never rewritten, so existing cards and their stored names are untouched.

SQLite review notes:

- SQLite cannot add a table-level foreign key to an existing table, but
  ``ALTER TABLE ... ADD COLUMN ... REFERENCES users(id)`` records a real
  foreign key (visible in ``PRAGMA foreign_key_list``). The statement
  deliberately mirrors the inline clause written by the
  ``database.initialize_database`` bootstrap so the migrated schema and the
  fresh bootstrap schema stay signature-identical (pinned by
  ``tests/test_alembic_schema.py`` and ``tests/test_assignee_identity.py``).
  It is emitted through ``op.execute`` for the same deterministic reason as
  in ``0002_agent_role``.
- Adding a nullable column with no default touches no existing row values:
  cards, comments, users, sessions, counters and login state survive
  unchanged.
- Downgrade rebuilds ``cards`` without the column (Alembic batch mode,
  which handles the copy/swap/rename), preserving every remaining value.

PostgreSQL review notes:

- The column is rendered BIGINT (matching SQLite's 64-bit INTEGER semantics
  used throughout the chain) and the foreign key is a named constraint
  matching PostgreSQL's deterministic ``cards_assignee_id_fkey`` shape, so
  the downgrade can drop it by name. The offline stream contains no
  SQLite-only syntax.
- No production cutover is implied: online PostgreSQL migrations remain
  disabled and operators apply the reviewed offline SQL.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_assignee_identity"
down_revision: str | Sequence[str] | None = "0002_agent_role"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite renders INTEGER and stores 64-bit values; PostgreSQL renders BIGINT.
BIG_INTEGER = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

# Byte-for-byte mirror of the bootstrap DDL clause added to
# database.initialize_database() in Batch B.
_SQLITE_ADD_COLUMN = (
    "ALTER TABLE cards ADD COLUMN assignee_id INTEGER REFERENCES users(id)"
)

_CONSTRAINT_NAME = "cards_assignee_id_fkey"


def upgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.add_column(
            "cards",
            sa.Column("assignee_id", BIG_INTEGER, nullable=True),
        )
        op.create_foreign_key(
            _CONSTRAINT_NAME,
            "cards",
            "users",
            ["assignee_id"],
            ["id"],
        )
        return

    op.execute(_SQLITE_ADD_COLUMN)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.drop_constraint(_CONSTRAINT_NAME, "cards", type_="foreignkey")
        op.drop_column("cards", "assignee_id")
        return

    with op.batch_alter_table("cards") as batch_op:
        batch_op.drop_column("assignee_id")
