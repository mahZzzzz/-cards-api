"""Baseline schema matching the legacy SQLite database.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-10

The statements mirror database.initialize_database() exactly: the same seven
tables, column types, nullability, defaults, primary keys, foreign keys,
unique constraint and role check. No indexes are added beyond those SQLite
creates for primary keys and unique constraints.

PostgreSQL review notes:

- SQLite stores identifiers in 64-bit INTEGER columns. PostgreSQL uses
  BIGINT/BIGSERIAL through a SQLite INTEGER variant, preserving SQLite's
  capacity without changing the SQLite schema signature.
- TEXT timestamps are intentionally retained in this step. Converting them to
  timestamptz belongs to the data-migration phase because authentication and
  session code parses ISO strings.
- TEXT primary keys, the role CHECK constraint, defaults and foreign keys are
  valid PostgreSQL DDL and need no change.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite renders INTEGER and stores 64-bit values. PostgreSQL renders BIGINT
# and uses BIGSERIAL for auto-incrementing primary keys.
BIG_INTEGER = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    # SQLite reports a legacy "INTEGER PRIMARY KEY" or "<TEXT> PRIMARY KEY"
    # column as notnull=0 in PRAGMA table_info, even though the application
    # always supplies the value. Use nullable=True on single-column primary
    # keys so the migrated schema matches that pragma exactly; composite
    # primary-key columns remain explicitly NOT NULL as before.
    op.create_table(
        "cards",
        sa.Column("id", BIG_INTEGER, nullable=True, primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column(
            "description",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'spec'"),
        ),
        sa.Column("assignee", sa.Text(), nullable=True),
    )

    op.create_table(
        "comments",
        sa.Column("id", BIG_INTEGER, nullable=True, primary_key=True),
        sa.Column("card_id", BIG_INTEGER, nullable=False),
        sa.Column("author", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["card_id"], ["cards.id"]),
    )

    op.create_table(
        "counters",
        sa.Column("name", sa.Text(), nullable=True, primary_key=True),
        sa.Column("value", BIG_INTEGER, nullable=False),
    )

    op.create_table(
        "users",
        sa.Column("id", BIG_INTEGER, nullable=True, primary_key=True),
        sa.Column("username", sa.Text(), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.CheckConstraint("role IN ('admin', 'member')"),
    )

    op.create_table(
        "sessions",
        sa.Column("token_hash", sa.Text(), nullable=True, primary_key=True),
        sa.Column("user_id", BIG_INTEGER, nullable=False),
        sa.Column("expires_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
    )

    op.create_table(
        "login_attempts",
        sa.Column("attempt_key", sa.Text(), nullable=True, primary_key=True),
        sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("window_started_at", sa.Text(), nullable=False),
        sa.Column("locked_until", sa.Text(), nullable=True),
    )

    op.create_table(
        "ai_usage",
        sa.Column("user_id", BIG_INTEGER, nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("window_started_at", BIG_INTEGER, nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "route"),
    )


def downgrade() -> None:
    op.drop_table("ai_usage")
    op.drop_table("login_attempts")
    op.drop_table("sessions")
    op.drop_table("users")
    op.drop_table("counters")
    op.drop_table("comments")
    op.drop_table("cards")
