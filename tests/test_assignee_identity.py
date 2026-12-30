"""Batch B: identity-linked card assignment (written failing-first).

Instructor anchor (Mahshid Review Report, third review, 9 December 2026,
Feature 3 "Assignment" gap): "The assignee is free text, not a user or an
agent (confirmed policy N7-1), and GET /cards takes no filter, so there is
no 'My cards'." Week-5 next step: "make the assignee a user or agent ID".

Batch B adds the identity reference only:

- nullable ``cards.assignee_id`` INTEGER, database-level FK to ``users.id``,
  created by Alembic revision ``0003_assignee_identity`` on top of
  ``0002_agent_role`` (previous revisions are historical records);
- additive ``assignee_id`` on CardCreate / CardUpdate / CardRead with the
  legacy free-text ``assignee`` fully preserved (old clients keep working,
  stored text is never rewritten);
- deterministic exclusivity: a payload setting both non-null values is a
  422; setting one clears the other; each null clears its own field;
- unknown ids fail as a sanitized 422, and a concurrent user deletion
  cannot turn the foreign key into a 500 (the FK violation maps to the
  same 422 at the transaction boundary).

Out of scope here (pinned as unchanged by tests): the ?assignee= filter,
/auth/me, /users, the frontend, and any agent ownership policy — that
ownership question stays an open instructor decision.

Isolated databases only; the real cards.db is never opened by these tests.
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


ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS = ROOT / "migrations"

AGENT_REVISION = "0002_agent_role"
IDENTITY_REVISION = "0003_assignee_identity"
HEAD_REVISION = "0007_agent_operation_intent_hardening"

UNKNOWN_ASSIGNEE_ID_DETAIL = "Assignee does not reference a known user"
CONFLICTING_ASSIGNEES_DETAIL = "Cannot set both 'assignee' and 'assignee_id'"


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


def cards_sql(db_path: Path) -> str:
    rows = query_all(
        db_path,
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'cards'",
    )
    assert rows, "the cards table is missing"
    return rows[0][0]


def cards_columns(db_path: Path):
    return [row[1] for row in query_all(db_path, 'PRAGMA table_info("cards")')]


def cards_foreign_keys(db_path: Path):
    return [
        (row[2], row[3], row[4])
        for row in query_all(db_path, 'PRAGMA foreign_key_list("cards")')
    ]


# --------------------------------------------------------------------------
# Schema layers: bootstrap DDL, Alembic chain, FK integrity, parity
# --------------------------------------------------------------------------


def test_bootstrap_cards_table_has_assignee_id_with_fk():
    """The fresh SQLite bootstrap DDL carries the new nullable FK column."""

    connection = database.get_connection()

    try:
        info = {
            row[1]: row
            for row in connection.execute('PRAGMA table_info("cards")')
        }
        fks = [
            (row[2], row[3], row[4])
            for row in connection.execute('PRAGMA foreign_key_list("cards")')
        ]
    finally:
        connection.close()

    assert "assignee_id" in info
    assert info["assignee_id"][2] == "INTEGER"
    assert info["assignee_id"][3] == 0  # nullable
    assert ("users", "assignee_id", "id") in fks


def test_bootstrap_fk_rejects_unknown_assignee_id():
    """Database-level integrity even if application validation is bypassed.

    A raw INSERT with PRAGMA foreign_keys ON must be refused by the schema
    (this proves the constraint exists in the bootstrap DDL, independent of
    the repository's race-handling translation).
    """
    connection = database.get_connection()

    try:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO cards (id, title, description, status,"
                " assignee, assignee_id) VALUES (1, 'direct', '', 'spec',"
                " NULL, 999)"
            )
    finally:
        connection.close()


def test_alembic_head_adds_assignee_id_and_preserves_data(tmp_path):
    db_path = tmp_path / "head.db"
    config = alembic_config(db_path)
    command.upgrade(config, AGENT_REVISION)

    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.execute(
                "INSERT INTO users (username, password_hash, role,"
                " created_at) VALUES ('owner', 'h', 'member',"
                " '2026-01-01')"
            )
            connection.execute(
                "INSERT INTO cards (id, title, description, status,"
                " assignee) VALUES (7, 'Legacy card', '', 'spec',"
                " 'free text')"
            )
    finally:
        connection.close()

    command.upgrade(config, "head")

    assert "assignee_id" in cards_columns(db_path)
    assert ("users", "assignee_id", "id") in cards_foreign_keys(db_path)

    # Historical assignment text and user rows are untouched.
    assert query_all(
        db_path, "SELECT id, assignee, assignee_id FROM cards"
    ) == [(7, "free text", None)]
    assert query_all(
        db_path, "SELECT username, role FROM users"
    ) == [("owner", "member")]

    # The FK now resolves against the real users table.
    insert_user = query_all(
        db_path, "SELECT id FROM users WHERE username = 'owner'"
    )[0][0]
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            connection.execute(
                "UPDATE cards SET assignee_id = ? WHERE id = 7",
                (insert_user,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                connection.execute(
                    "UPDATE cards SET assignee_id = 999 WHERE id = 7"
                )
    finally:
        connection.close()


def test_alembic_downgrade_removes_column_keeps_legacy_rows(tmp_path):
    db_path = tmp_path / "down.db"
    config = alembic_config(db_path)
    command.upgrade(config, "head")

    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.execute(
                "INSERT INTO cards (id, title, description, status,"
                " assignee, assignee_id) VALUES (1, 'Kept', '', 'spec',"
                " 'text', NULL)"
            )
    finally:
        connection.close()

    command.downgrade(config, AGENT_REVISION)

    assert "assignee_id" not in cards_columns(db_path)
    assert query_all(db_path, "SELECT title, assignee FROM cards") == [
        ("Kept", "text")
    ]

    command.upgrade(config, "head")
    assert "assignee_id" in cards_columns(db_path)


def test_recorded_head_revision_is_the_current_head():
    """The two drift-guard constants must track the new head."""

    assert database.POSTGRES_BASELINE_REVISION == HEAD_REVISION

    from app.data_migration.spec import EXPECTED_ALEMBIC_REVISION

    assert EXPECTED_ALEMBIC_REVISION == HEAD_REVISION


def test_postgresql_offline_sql_adds_column_and_fk():
    import io

    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option(
        "sqlalchemy.url",
        "postgresql+psycopg://user:secret@localhost/cards",
    )
    config.output_buffer = io.StringIO()
    command.upgrade(config, "head", sql=True)
    sql = config.output_buffer.getvalue()

    assert "ADD COLUMN assignee_id BIGINT" in sql
    assert (
        "ADD CONSTRAINT cards_assignee_id_fkey "
        "FOREIGN KEY(assignee_id) REFERENCES users (id)" in sql
    )
    lowered = sql.casefold()
    assert "pragma" not in lowered
    assert "begin immediate" not in lowered


def test_data_migration_spec_declares_assignee_id():
    from app.data_migration.spec import TABLES_BY_NAME

    cards = TABLES_BY_NAME["cards"]
    assert "assignee_id" in cards.column_names
    assert ("assignee_id", "users", "id") in [
        (r.column, r.parent_table, r.parent_column) for r in cards.references
    ]


def _snapshot_source(tmp_path, cards_rows):
    """A minimal valid source DB written directly (six-column cards)."""
    import sqlite3 as _sqlite3

    from app.data_migration.spec import read_sqlite_snapshot

    path = tmp_path / "snapshot.db"
    connection = _sqlite3.connect(path)

    try:
        connection.executescript(
            """
            CREATE TABLE cards (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'spec',
                assignee TEXT,
                assignee_id INTEGER REFERENCES users(id)
            );
            CREATE TABLE comments (
                id INTEGER PRIMARY KEY,
                card_id INTEGER NOT NULL,
                author TEXT NOT NULL,
                text TEXT NOT NULL,
                FOREIGN KEY (card_id) REFERENCES cards(id)
            );
            CREATE TABLE counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin','member','agent')),
                created_at TEXT NOT NULL
            );
            CREATE TABLE sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE TABLE login_attempts (
                attempt_key TEXT PRIMARY KEY,
                failed_count INTEGER NOT NULL,
                window_started_at TEXT NOT NULL,
                locked_until TEXT
            );
            CREATE TABLE ai_usage (
                user_id INTEGER NOT NULL,
                route TEXT NOT NULL,
                window_started_at INTEGER NOT NULL,
                request_count INTEGER NOT NULL,
                PRIMARY KEY (user_id, route)
            );
            CREATE TABLE agent_runs (
                id INTEGER PRIMARY KEY,
                card_id INTEGER NOT NULL REFERENCES cards(id),
                agent_id INTEGER NOT NULL REFERENCES users(id),
                requested_by INTEGER NOT NULL REFERENCES users(id),
                idempotency_key TEXT NOT NULL UNIQUE,
                claim_state TEXT NOT NULL DEFAULT 'claimed'
                    CHECK (claim_state IN ('claimed', 'expired', 'released')),
                fencing_token INTEGER NOT NULL,
                lease_expires_at INTEGER NOT NULL,
                heartbeat_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE agent_run_events (
                id INTEGER PRIMARY KEY,
                run_id INTEGER REFERENCES agent_runs(id),
                card_id INTEGER NOT NULL,
                agent_id INTEGER NOT NULL,
                actor_id INTEGER,
                event TEXT NOT NULL,
                outcome TEXT NOT NULL
                    CHECK (outcome IN ('success', 'failure')),
                reason TEXT,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE agent_run_lifecycle (
                run_id INTEGER NOT NULL PRIMARY KEY,
                card_id INTEGER NOT NULL REFERENCES cards(id),
                agent_id INTEGER NOT NULL REFERENCES users(id),
                worker_id TEXT NOT NULL,
                fencing_token INTEGER NOT NULL,
                state TEXT NOT NULL,
                transition_seq INTEGER NOT NULL DEFAULT 0,
                last_transition_id TEXT,
                last_reason TEXT,
                requires_reconciliation INTEGER NOT NULL DEFAULT 0,
                recovery_required_at INTEGER,
                recovered_at INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE agent_run_lifecycle_transitions (
                run_id INTEGER NOT NULL REFERENCES agent_run_lifecycle(run_id),
                transition_seq INTEGER NOT NULL,
                transition_id TEXT,
                from_state TEXT,
                to_state TEXT NOT NULL,
                reason TEXT,
                event TEXT NOT NULL,
                actor_kind TEXT NOT NULL,
                actor_id INTEGER REFERENCES users(id),
                worker_id TEXT,
                requires_reconciliation INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (run_id, transition_seq)
            );
            CREATE TABLE agent_run_operation_intents (
                operation_id TEXT PRIMARY KEY,
                run_id INTEGER NOT NULL REFERENCES agent_run_lifecycle(run_id),
                operation_type TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                fingerprint_version TEXT NOT NULL,
                request_fingerprint TEXT NOT NULL,
                worker_id TEXT NOT NULL,
                fencing_token INTEGER NOT NULL,
                lifecycle_version INTEGER NOT NULL,
                state TEXT NOT NULL,
                version INTEGER NOT NULL,
                external_operation_id TEXT,
                reconciliation_reason TEXT,
                reconciliation_metadata TEXT NOT NULL,
                dispatch_started_at INTEGER,
                completed_at INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE agent_run_operation_intent_events (
                operation_id TEXT NOT NULL REFERENCES agent_run_operation_intents(operation_id),
                event_seq INTEGER NOT NULL,
                event_id TEXT,
                event TEXT NOT NULL,
                from_state TEXT,
                to_state TEXT NOT NULL,
                reason TEXT,
                actor_kind TEXT NOT NULL,
                actor_id INTEGER REFERENCES users(id),
                worker_id TEXT,
                fencing_token INTEGER,
                lifecycle_version INTEGER,
                version INTEGER NOT NULL,
                external_operation_id TEXT,
                metadata TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (operation_id, event_seq)
            );
            INSERT INTO users (id, username, password_hash, role, created_at)
                VALUES (1, 'owner', 'h', 'member', '2026-01-01');
            """
        )
        connection.executemany(
            "INSERT INTO cards (id, title, description, status, assignee,"
            " assignee_id) VALUES (?, ?, ?, ?, ?, ?)",
            cards_rows,
        )
        connection.execute(
            "INSERT INTO counters (name, value) VALUES ('next_card_id', 5)"
        )
        connection.execute(
            "INSERT INTO counters (name, value) VALUES ('next_comment_id', 1)"
        )
        connection.commit()
    finally:
        connection.close()

    return read_sqlite_snapshot(path)


def test_snapshot_accepts_null_and_linked_assignees(tmp_path):
    """Unassigned cards are not orphans; a linked id resolves to users."""
    from app.data_migration.spec import read_sqlite_snapshot  # noqa: F401

    snapshot = _snapshot_source(
        tmp_path,
        [
            (1, "Unassigned", "", "spec", None, None),
            (3, "Linked", "", "ready", None, 1),
            (4, "Legacy text", "", "spec", "someone", None),
        ],
    )

    assert snapshot.row_counts["cards"] == 3


def test_snapshot_rejects_orphaned_assignee_id(tmp_path):
    from app.data_migration.spec import SourceValidationError

    with pytest.raises(SourceValidationError, match="assignee_id"):
        _snapshot_source(
            tmp_path,
            [(1, "Orphan", "", "spec", None, 999)],
        )


# --------------------------------------------------------------------------
# API contracts: additive fields, exclusivity, clearing, validation
# --------------------------------------------------------------------------


def test_create_card_with_assignee_id(admin_client, seeded_users):
    response = admin_client.post(
        "/cards",
        json={"title": "Identity card", "assignee_id": seeded_users["member"]["id"]},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["assignee_id"] == seeded_users["member"]["id"]
    assert body["assignee"] is None  # exclusive representation


def test_create_card_both_assignee_fields_is_422(admin_client, seeded_users):
    response = admin_client.post(
        "/cards",
        json={
            "title": "Ambiguous",
            "assignee": "someone",
            "assignee_id": seeded_users["member"]["id"],
        },
    )

    assert response.status_code == 422
    assert CONFLICTING_ASSIGNEES_DETAIL in response.text


def test_create_card_unknown_assignee_id_is_422(admin_client):
    response = admin_client.post("/cards", json={"title": "Ghost", "assignee_id": 4242})

    assert response.status_code == 422
    assert UNKNOWN_ASSIGNEE_ID_DETAIL in response.text

    # Nothing half-written: the rejected card must not exist.
    assert response.json().get("detail") is not None
    assert admin_client.get("/cards").json() == []


def test_patch_sets_assignee_id_and_clears_legacy_text(member_client, seeded_users):
    card = member_client.post(
        "/cards", json={"title": "Switch me", "assignee": "old text"}
    ).json()

    updated = member_client.patch(
        f"/cards/{card['id']}",
        json={"assignee_id": seeded_users["admin"]["id"]},
    )

    assert updated.status_code == 200
    assert updated.json()["assignee_id"] == seeded_users["admin"]["id"]
    assert updated.json()["assignee"] is None


def test_patch_legacy_assignee_text_clears_assignee_id(member_client, seeded_users):
    card = member_client.post(
        "/cards", json={"title": "Switch back", "assignee_id": seeded_users["admin"]["id"]}
    ).json()

    updated = member_client.patch(
        f"/cards/{card['id']}", json={"assignee": "free text"}
    )

    assert updated.status_code == 200
    assert updated.json()["assignee"] == "free text"
    assert updated.json()["assignee_id"] is None


def test_patch_clears_assignee_id_only(member_client, seeded_users):
    card = member_client.post(
        "/cards", json={"title": "Clear id", "assignee_id": seeded_users["admin"]["id"]}
    ).json()

    updated = member_client.patch(f"/cards/{card['id']}", json={"assignee_id": None})

    assert updated.status_code == 200
    assert updated.json()["assignee_id"] is None
    assert updated.json()["assignee"] is None


def test_patch_legacy_null_clearing_still_works(member_client):
    """Requirement 8: PATCH {"assignee": null} keeps its documented meaning."""
    card = member_client.post(
        "/cards", json={"title": "Legacy clear", "assignee": "someone"}
    ).json()

    updated = member_client.patch(f"/cards/{card['id']}", json={"assignee": None})

    assert updated.status_code == 200
    assert updated.json()["assignee"] is None
    assert updated.json()["assignee_id"] is None


def test_patch_both_conflicting_values_is_422(member_client, seeded_users):
    card = member_client.post("/cards", json={"title": "Conflict"}).json()

    response = member_client.patch(
        f"/cards/{card['id']}",
        json={"assignee": "text", "assignee_id": seeded_users["admin"]["id"]},
    )

    assert response.status_code == 422
    assert CONFLICTING_ASSIGNEES_DETAIL in response.text
    assert (
        member_client.get(f"/cards/{card['id']}").json()["assignee_id"] is None
    )


def test_patch_unknown_assignee_id_is_422_and_changes_nothing(
    member_client, seeded_users
):
    card = member_client.post(
        "/cards",
        json={"title": "Safe", "assignee": "keeper", "description": "keep"},
    ).json()

    response = member_client.patch(
        f"/cards/{card['id']}", json={"assignee_id": 8888, "title": "hijacked"}
    )

    assert response.status_code == 422
    stored = member_client.get(f"/cards/{card['id']}").json()
    assert stored["title"] == "Safe"
    assert stored["assignee"] == "keeper"
    assert stored["assignee_id"] is None


def test_assignee_id_accepts_agent_accounts(admin_client, seeded_agent):
    card = admin_client.post(
        "/cards",
        json={"title": "For the runner", "assignee_id": seeded_agent["id"]},
    )

    assert card.status_code == 201
    assert card.json()["assignee_id"] == seeded_agent["id"]


def test_assignee_id_rejects_non_positive_values(admin_client):
    for bad in (0, -1):
        response = admin_client.post(
            "/cards", json={"title": "Bad id", "assignee_id": bad}
        )
        assert response.status_code == 422


def test_card_read_shape_is_additive(admin_client):
    """Legacy consumers see the same fields plus assignee_id; nothing was
    removed and the OpenAPI schema gained the property."""

    card = admin_client.post("/cards", json={"title": "Shape"}).json()

    assert set(card) == {
        "id",
        "title",
        "description",
        "status",
        "assignee",
        "assignee_id",
    }

    spec = main_module.app.openapi()["components"]["schemas"]
    for name in ("CardCreate", "CardUpdate", "CardRead"):
        assert "assignee_id" in spec[name]["properties"], name
        assert "assignee" in spec[name]["properties"], name


def test_illegal_transition_keeps_precedence_over_unknown_assignee(
    member_client,
):
    """Deterministic order: the existing 409 still wins on mixed payloads."""
    card = member_client.post("/cards", json={"title": "Order"}).json()

    response = member_client.patch(
        f"/cards/{card['id']}",
        json={"status": "done", "assignee_id": 9999},
    )

    assert response.status_code == 409


# --------------------------------------------------------------------------
# Transaction-boundary race: FK violation must never surface as a 500
# --------------------------------------------------------------------------


def test_concurrent_user_delete_surfaces_422_not_500(
    member_client, seeded_users, monkeypatch
):
    """The existence check can pass, then the referenced user vanishes
    before the locked UPDATE runs. The FK catch inside the repository must
    answer the same sanitized 422."""
    from app.cards import repository

    card = member_client.post("/cards", json={"title": "Race"}).json()

    monkeypatch.setattr(repository, "user_exists", lambda user_id: True)

    response = member_client.patch(
        f"/cards/{card['id']}", json={"assignee_id": 12345}
    )

    assert response.status_code == 422
    assert UNKNOWN_ASSIGNEE_ID_DETAIL in response.text
    assert member_client.get(f"/cards/{card['id']}").json()["assignee_id"] is None


def test_delete_referenced_user_fails_closed_in_database(admin_client, seeded_users):
    """Batch B stores the reference but defines no user-deletion route: a
    database-level user delete must not silently orphan a card (RESTRICT
    via FK while enforcement is on) — the documented operator constraint."""
    card = admin_client.post(
        "/cards",
        json={"title": "Assigned", "assignee_id": seeded_users["member"]["id"]},
    ).json()

    connection = database.get_connection()
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "DELETE FROM users WHERE id = ?",
                (seeded_users["member"]["id"],),
            )
    finally:
        connection.close()

    assert admin_client.get(f"/cards/{card['id']}").json()["assignee_id"] == (
        seeded_users["member"]["id"]
    )


# --------------------------------------------------------------------------
# Transaction & audit correctness (requirement 10): the M-13 pre-image and
# sanitized event conventions must hold for the new field.
# --------------------------------------------------------------------------


def test_assignee_id_change_is_audited_by_key_not_value(
    admin_client, seeded_users, security_caplog_helper
):
    """A successful identity assignment records only the changed field NAME
    (assignee_id) in fields_changed, never the user id, title, description
    or assignee text, matching the M-13 sanitization rule."""
    card_id = admin_client.post("/cards", json={"title": "Audited"}).json()["id"]

    member_id = seeded_users["member"]["id"]
    response = admin_client.patch(
        f"/cards/{card_id}",
        json={"assignee_id": member_id, "title": "SECRET-TITLE-7a"},
    )
    assert response.status_code == 200

    events = [
        record.security
        for record in security_caplog_helper.records
        if getattr(record, "security", None) is not None
        and record.security["event"] == "card.updated"
    ]
    assert len(events) == 1
    event = events[0]

    changed = set((event.get("fields_changed") or "").split(","))
    assert {"assignee_id", "title"} <= changed

    # Values never reach the audit event.
    import json as _json

    dumped = _json.dumps(event, ensure_ascii=False)
    assert "SECRET-TITLE-7a" not in dumped
    assert f'"{member_id}"' not in dumped  # id not echoed as a string value
    assert event["card_id"] == card_id


def test_legacy_text_card_reports_null_assignee_id(admin_client):
    """Old clients reading a legacy card see the prior fields plus
    assignee_id: None and can still parse the payload."""
    card_id = admin_client.post(
        "/cards", json={"title": "Old client", "assignee": "Someone"}
    ).json()["id"]

    body = admin_client.get(f"/cards/{card_id}").json()

    assert body["assignee"] == "Someone"
    assert body["assignee_id"] is None


# --------------------------------------------------------------------------
# Transaction boundary preserved: identity write + concurrent status change
# still decide from the durable row (PR #12 semantics), and a denied or
# failed status move must not partially apply an identity assignment.
# --------------------------------------------------------------------------


def test_status_denial_rolls_back_identity_in_same_patch(
    agent_client, admin_client, seeded_users
):
    """Agent PATCH that mixes an allowed identity change with a forbidden
    approval must apply neither (single-transaction atomicity + Batch D)."""
    card_id = admin_client.post("/cards", json={"title": "Atomic"}).json()["id"]

    response = agent_client.patch(
        f"/cards/{card_id}",
        json={"status": "ready", "assignee_id": seeded_users["member"]["id"]},
    )

    assert response.status_code == 403

    stored = admin_client.get(f"/cards/{card_id}").json()
    assert stored["status"] == "spec"
    assert stored["assignee_id"] is None


@pytest.fixture
def security_caplog_helper(caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger="cards.security")
    return caplog


# --------------------------------------------------------------------------
# Batch D invariants must survive Batch B
# --------------------------------------------------------------------------


def test_agent_transition_denials_survive_identity_assignment(
    agent_client, admin_client, seeded_agent
):
    card = admin_client.post(
        "/cards",
        json={"title": "Guarded", "assignee_id": seeded_agent["id"]},
    ).json()

    approval = agent_client.patch(f"/cards/{card['id']}", json={"status": "ready"})
    assert approval.status_code == 403
