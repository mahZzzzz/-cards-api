"""Agent role foundation: widen the users.role CHECK to include 'agent'.

Revision ID: 0002_agent_role
Revises: 0001_initial
Create Date: 2026-12-15

Batch A of the agent-identity work (instructor review of 9 December 2026,
Feature 13: "No agent accounts, so the plan's check ('an agent token cannot
move a card to Done') cannot apply"). This revision only widens the role
constraint; the card-transition restrictions for agents land in Batch D, and
no real agent accounts may be provisioned until then.

The baseline ``0001_initial`` is a historical record and is not edited.

SQLite review notes:

- SQLite cannot alter a CHECK constraint in place, so the table is rebuilt
  through the copy/swap/rename sequence Alembic's batch mode performs
  internally. The replacement DDL mirrors the single CREATE TABLE statement
  in ``database.initialize_database`` column for column, so the rebuilt
  schema stays signature-identical to the bootstrap schema (checked by
  ``tests/test_alembic_schema.py``).
- ``username TEXT NOT NULL UNIQUE`` is re-declared in the new table so the
  implicit unique index keeps the same shape.
- No rows are rewritten or dropped: IDs, usernames, password hashes, roles,
  created_at values and every referencing row (``sessions.user_id``) survive
  unchanged. The Alembic engine keeps ``foreign_keys`` OFF, so the swap
  never trips enforcement mid-rebuild, and ``sessions`` resolves its FK by
  name against the rebuilt table afterwards.
- Downgrade restores the exact two-role constraint. It fails while any
  ``role = 'agent'`` row exists, which is the intended behavior: agent rows
  must be removed by the operator first (documented in README.md).

PostgreSQL review notes:

- The unnamed CHECK from the baseline receives PostgreSQL's deterministic
  default name ``users_role_check``, so it is dropped and re-added by name.
  Only ALTER TABLE statements are emitted; no SQLite-only syntax reaches
  the offline SQL stream (pinned by ``tests/test_agent_role.py``).
- TEXT columns and ISO-string timestamps are untouched by this revision.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_agent_role"
down_revision: str | Sequence[str] | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Mirrors database.initialize_database() exactly, except for the widened
# role list in the CHECK constraint.
_USERS_TABLE_TEMPLATE = """
CREATE TABLE users_0002_swap (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL
        CHECK (role IN (%ROLE_VALUES%)),
    created_at TEXT NOT NULL
)
"""

_ROLE_COPY_SQL = """
INSERT INTO users_0002_swap (
    id, username, password_hash, role, created_at
)
SELECT id, username, password_hash, role, created_at
FROM users
"""

_AGENT_ROLE_VALUES = "'admin', 'member', 'agent'"
_BASELINE_ROLE_VALUES = "'admin', 'member'"

# The unnamed baseline CHECK receives this deterministic PostgreSQL name.
_CONSTRAINT_NAME = "users_role_check"


def _rebuild_sqlite_users(role_values: str) -> None:
    op.execute(_USERS_TABLE_TEMPLATE.replace("%ROLE_VALUES%", role_values))
    op.execute(_ROLE_COPY_SQL)
    op.execute("DROP TABLE users")
    op.execute("ALTER TABLE users_0002_swap RENAME TO users")


def upgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.drop_constraint(_CONSTRAINT_NAME, "users", type_="check")
        op.create_check_constraint(
            _CONSTRAINT_NAME,
            "users",
            f"role IN ({_AGENT_ROLE_VALUES})",
        )
        return

    _rebuild_sqlite_users(_AGENT_ROLE_VALUES)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.drop_constraint(_CONSTRAINT_NAME, "users", type_="check")
        op.create_check_constraint(
            _CONSTRAINT_NAME,
            "users",
            f"role IN ({_BASELINE_ROLE_VALUES})",
        )
        return

    _rebuild_sqlite_users(_BASELINE_ROLE_VALUES)
