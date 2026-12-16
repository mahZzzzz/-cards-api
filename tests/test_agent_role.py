"""Batch A: the agent role foundation (written failing-first).

Instructor anchors (Mahshid Review Report, third review, 9 December 2026):
Feature 13 "Login, agent accounts and roles" — "No agent accounts, so the
plan's check ('an agent token cannot move a card to Done') cannot apply",
Tests coverage row 13 — "Human roles only", and the week-5 next step
"Add agent accounts (a role that cannot approve or move to `done`) ...".

Batch A introduces only the role itself and the schema/validation layers
that pin it: the SQLite bootstrap DDL, the Alembic chain (new revision
0002_agent_role, the baseline 0001_initial is never edited), and the
data-migration row validator. Card-transition restrictions for agents are
Batch D; until then no real agent accounts may be provisioned.

Safety gate proven here: an agent token authenticates like any signed-in
user and is still rejected by ``require_admin``; nothing in Batch A grants
agents (or revokes from humans) any card permission.

Every test uses a fresh temporary SQLite file. The project's real
``cards.db`` is never opened, migrated or stamped.
"""

import re
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

import database
import app.main as main_module
from app.data_migration.spec import (
    DataValidationError,
    TABLES_BY_NAME,
    USER_ROLES,
    validate_row,
)


ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS = ROOT / "migrations"

BASELINE_REVISION = "0001_initial"
AGENT_REVISION = "0002_agent_role"


def alembic_config(db_path: Path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{db_path.as_posix()}",
    )
    return config


def query_all(db_path: Path, sql: str, params=()):
    connection = sqlite3.connect(db_path)

    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def users_table_sql(db_path: Path) -> str:
    rows = query_all(
        db_path,
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'",
    )

    assert rows, "the users table is missing"

    return rows[0][0]


def insert_user(db_path: Path, username: str, role: str):
    connection = sqlite3.connect(db_path)

    try:
        with connection:
            connection.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, created_at
                )
                VALUES (?, 'stored-hash', ?, '2026-01-01T00:00:00+00:00')
                """,
                (username, role),
            )
    finally:
        connection.close()


# --------------------------------------------------------------------------
# Schema layers: the role constraint must accept 'agent' everywhere it is
# pinned, and keep rejecting anything else.
# --------------------------------------------------------------------------


def test_bootstrap_schema_accepts_agent_role():
    """database.initialize_database() must store users with role 'agent'."""

    user_id = database.create_user(
        "bootstrap-agent",
        "stored-hash",
        "agent",
        "2026-01-01T00:00:00+00:00",
    )

    row = database.get_user_by_id(user_id)

    assert row is not None
    assert row["role"] == "agent"


def test_bootstrap_schema_still_rejects_unknown_role():
    """Widening to three roles must not turn the CHECK into a no-op."""

    with pytest.raises(sqlite3.IntegrityError):
        database.create_user(
            "wizard",
            "stored-hash",
            "wizard",
            "2026-01-01T00:00:00+00:00",
        )


def test_alembic_head_adds_agent_role(tmp_path):
    """upgrade head creates a users.role CHECK that includes 'agent'."""

    db_path = tmp_path / "head.db"
    command.upgrade(alembic_config(db_path), "head")

    assert "'agent'" in users_table_sql(db_path)

    insert_user(db_path, "migrated-agent", "agent")

    rows = query_all(
        db_path,
        "SELECT role FROM users WHERE username = 'migrated-agent'",
    )
    assert rows == [("agent",)]


def test_alembic_head_still_rejects_unknown_role(tmp_path):
    db_path = tmp_path / "head-invalid.db"
    command.upgrade(alembic_config(db_path), "head")

    with pytest.raises(sqlite3.IntegrityError):
        insert_user(db_path, "wizard", "wizard")


def test_data_migration_spec_accepts_agent_role():
    """The SQLite-to-PostgreSQL row validator knows the agent role."""

    assert "agent" in USER_ROLES

    validate_row(
        TABLES_BY_NAME["users"],
        (1, "runner-1", "stored-hash", "agent", "2026-01-01"),
        0,
    )

    with pytest.raises(DataValidationError, match="role"):
        validate_row(
            TABLES_BY_NAME["users"],
            (2, "wizard", "stored-hash", "wizard", "2026-01-01"),
            1,
        )


# --------------------------------------------------------------------------
# Alembic revision discipline: 0002 exists on top of the untouched baseline,
# preserves data on upgrade, and restores the two-role constraint on
# downgrade.
# --------------------------------------------------------------------------


def test_alembic_chain_keeps_baseline_and_adds_agent_revision(tmp_path):
    """0001_initial is preserved exactly; 0002 replaces it as head."""

    db_path = tmp_path / "chain.db"
    config = alembic_config(db_path)

    command.upgrade(config, BASELINE_REVISION)
    baseline_sql = users_table_sql(db_path)

    command.upgrade(config, "head")

    assert "'agent'" in users_table_sql(db_path)
    assert baseline_sql != users_table_sql(db_path)

    # The baseline file is a historical record: it must still render the
    # original two-role constraint when replayed on its own.
    assert "CHECK (role IN ('admin', 'member'))" in baseline_sql


def test_alembic_upgrade_preserves_users_and_sessions(tmp_path):
    """Batch A must never rewrite user, password or session rows."""

    db_path = tmp_path / "preserve.db"
    config = alembic_config(db_path)
    command.upgrade(config, BASELINE_REVISION)

    connection = sqlite3.connect(db_path)

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        with connection:
            connection.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, created_at
                )
                VALUES
                    ('admin', 'admin-hash', 'admin',
                     '2026-01-01T00:00:00+00:00'),
                    ('owner', 'owner-hash', 'member',
                     '2026-01-01T00:00:00+00:00')
                """
            )
            admin_id = connection.execute(
                "SELECT id FROM users WHERE username = 'admin'"
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO sessions (token_hash, user_id, expires_at)
                VALUES ('token-a', ?, '2026-12-31T00:00:00+00:00')
                """,
                (admin_id,),
            )
    finally:
        connection.close()

    command.upgrade(config, "head")

    users = query_all(
        db_path,
        "SELECT username, password_hash, role FROM users ORDER BY username",
    )
    assert users == [
        ("admin", "admin-hash", "admin"),
        ("owner", "owner-hash", "member"),
    ]

    # The sessions FK must still resolve to the rebuilt users row.
    joined = query_all(
        db_path,
        """
        SELECT sessions.token_hash, users.username
        FROM sessions
        JOIN users ON users.id = sessions.user_id
        """,
    )
    assert joined == [("token-a", "admin")]


def test_alembic_downgrade_restores_two_role_constraint(tmp_path):
    """downgrade to 0001 removes 'agent' again without losing human rows."""

    db_path = tmp_path / "downgrade.db"
    config = alembic_config(db_path)
    command.upgrade(config, "head")

    insert_user(db_path, "human", "member")

    # Batch A ships no agent deprovisioning tooling: the operator removes
    # agent rows before rolling the constraint back, matching the README
    # safety gate that no real agent accounts exist.
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.execute("DELETE FROM users WHERE role = 'agent'")
    finally:
        connection.close()

    command.downgrade(config, BASELINE_REVISION)

    assert "'agent'" not in users_table_sql(db_path)

    remaining = query_all(
        db_path,
        "SELECT username FROM users WHERE username = 'human'",
    )
    assert remaining == [("human",)]

    with pytest.raises(sqlite3.IntegrityError):
        insert_user(db_path, "late-agent", "agent")

    insert_user(db_path, "still-a-member", "member")


def test_postgresql_offline_sql_replaces_role_constraint():
    """The Postgres offline stream drops and re-adds the named CHECK."""

    from alembic import command as alembic_command
    import io

    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option(
        "sqlalchemy.url",
        "postgresql+psycopg://user:secret@localhost/cards",
    )
    config.output_buffer = io.StringIO()

    alembic_command.upgrade(config, "head", sql=True)
    sql = config.output_buffer.getvalue()

    assert "ALTER TABLE users DROP CONSTRAINT users_role_check" in sql
    assert (
        "CHECK (role IN ('admin', 'member', 'agent'))" in sql
    )

    lowered = sql.casefold()

    # The Postgres branch must never leak SQLite batch-rebuild syntax.
    assert "pragma" not in lowered
    assert "begin immediate" not in lowered


# --------------------------------------------------------------------------
# Authentication behavior: an agent is a real principal, but Batch A grants
# it nothing beyond an ordinary signed-in user and never admin rights.
# --------------------------------------------------------------------------


def test_agent_can_log_in_and_token_authenticates(seeded_agent):
    client = TestClient(main_module.app)

    response = client.post(
        "/auth/login",
        json={
            "username": seeded_agent["username"],
            "password": seeded_agent["password"],
        },
    )

    assert response.status_code == 200

    body = response.json()
    assert body["role"] == "agent"
    assert body["username"] == seeded_agent["username"]

    client.headers["Authorization"] = f"Bearer {body['access_token']}"

    # Card reads only require a signed-in user (N7-2): the agent token
    # behaves like a member token until Batch D restricts transitions.
    assert client.get("/cards").status_code == 200


def test_agent_token_is_rejected_by_require_admin(seeded_agent, admin_client, agent_client):
    card = admin_client.post("/cards", json={"title": "Agent target"})
    assert card.status_code == 201

    # require_admin must keep rejecting the new role: only DELETE is
    # admin-gated today, and Batch A changes no card permissions.
    assert agent_client.delete(f"/cards/{card.json()['id']}").status_code == 403


def test_existing_roles_keep_their_contract(seeded_users, admin_client, member_client):
    """Regression guard: humans' documented behavior is untouched."""

    assert admin_client.get("/cards").status_code == 200
    assert member_client.get("/cards").status_code == 200

    card = member_client.post("/cards", json={"title": "Member card"})
    assert card.status_code == 201

    # Members can still move cards exactly as before Batch A.
    moved = member_client.patch(
        f"/cards/{card.json()['id']}",
        json={"status": "ready"},
    )
    assert moved.status_code == 200

    assert member_client.delete(f"/cards/{card.json()['id']}").status_code == 403
