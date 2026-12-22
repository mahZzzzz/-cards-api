"""DB-API persistence for Agent Run claims and sanitized audit events.

The repository owns raw SQL only. Domain validation, transaction
orchestration, error translation, and sanitized security logging live in
:mod:`app.agent_runs.service`.
"""

from __future__ import annotations

import database
from app.sql import backend_for, execute as execute_sql


AGENT_RUN_COUNTER = database.AGENT_RUN_COUNTER
AGENT_RUN_EVENT_COUNTER = database.AGENT_RUN_EVENT_COUNTER
AGENT_RUN_FENCING_COUNTER = database.AGENT_RUN_FENCING_COUNTER

_RUN_COLUMNS = (
    "id, card_id, agent_id, requested_by, idempotency_key, claim_state, "
    "fencing_token, lease_expires_at, heartbeat_at, created_at, updated_at"
)

_EVENT_COLUMNS = (
    "id, run_id, card_id, agent_id, actor_id, event, outcome, reason, "
    "created_at"
)


def begin_write(connection) -> None:
    """Open the write transaction before any read-modify-write sequence."""

    if backend_for(connection) == database.SQLITE_BACKEND:
        database._begin_sqlite_write(connection)


def select_card_for_update(connection, card_id: int):
    """Read the card row, taking a row lock on PostgreSQL."""

    sql = "SELECT id, status FROM cards WHERE id = ?"

    if backend_for(connection) != database.SQLITE_BACKEND:
        sql += " FOR UPDATE"

    row = execute_sql(connection, sql, (card_id,)).fetchone()
    return dict(row) if row is not None else None


def select_card_for_worker_update(connection, card_id: int):
    """Read card eligibility fields, taking a PostgreSQL row lock."""

    sql = "SELECT id, status, assignee_id FROM cards WHERE id = ?"

    if backend_for(connection) != database.SQLITE_BACKEND:
        sql += " FOR UPDATE"

    row = execute_sql(connection, sql, (card_id,)).fetchone()
    return dict(row) if row is not None else None


def select_ready_candidates(connection, limit: int):
    """Return bounded Ready cards assigned to existing agent-role users.

    Read-only: eligibility is filtered and bounded in SQL, ordered by card ID,
    and active (including lease-expired) claims are excluded.
    """

    rows = execute_sql(
        connection,
        """
        SELECT c.id AS card_id, c.assignee_id AS agent_id
        FROM cards AS c
        JOIN users AS u ON u.id = c.assignee_id
        WHERE c.status = 'ready'
          AND c.assignee_id IS NOT NULL
          AND u.role = 'agent'
          AND NOT EXISTS (
              SELECT 1
              FROM agent_runs AS r
              WHERE r.card_id = c.id
                AND r.claim_state = 'claimed'
          )
        ORDER BY c.id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def select_user(connection, user_id: int):
    """Read the minimal user fields needed to validate an agent identity."""

    row = execute_sql(
        connection,
        "SELECT id, role FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def select_run_by_idempotency_key(connection, idempotency_key: str):
    """Return the run row bound to an idempotency key, or None."""

    row = execute_sql(
        connection,
        f"SELECT {_RUN_COLUMNS} FROM agent_runs WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    return dict(row) if row is not None else None


def select_active_run_for_card(connection, card_id: int):
    """Return the card's active (claimed) run row, or None."""

    row = execute_sql(
        connection,
        f"""
        SELECT {_RUN_COLUMNS}
        FROM agent_runs
        WHERE card_id = ? AND claim_state = 'claimed'
        ORDER BY id
        LIMIT 1
        """,
        (card_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def select_run_by_id(connection, run_id: int, *, for_update: bool = False):
    """Return one run row by ID, optionally taking a PostgreSQL row lock."""

    sql = f"SELECT {_RUN_COLUMNS} FROM agent_runs WHERE id = ?"

    if for_update and backend_for(connection) != database.SQLITE_BACKEND:
        sql += " FOR UPDATE"

    row = execute_sql(connection, sql, (run_id,)).fetchone()
    return dict(row) if row is not None else None


def list_runs(connection, *, card_id: int | None = None):
    """Return persisted run rows ordered by ID."""

    if card_id is None:
        rows = execute_sql(
            connection,
            f"SELECT {_RUN_COLUMNS} FROM agent_runs ORDER BY id",
        ).fetchall()
    else:
        rows = execute_sql(
            connection,
            f"""
            SELECT {_RUN_COLUMNS}
            FROM agent_runs
            WHERE card_id = ?
            ORDER BY id
            """,
            (card_id,),
        ).fetchall()

    return [dict(row) for row in rows]


def allocate_run_id(connection) -> int:
    """Allocate the next run ID from the shared counters table."""

    return database.allocate_counter(
        connection,
        AGENT_RUN_COUNTER,
        "agent_runs",
    )


def allocate_event_id(connection) -> int:
    """Allocate the next audit event ID from the shared counters table."""

    return database.allocate_counter(
        connection,
        AGENT_RUN_EVENT_COUNTER,
        "agent_run_events",
    )


def allocate_fencing_token(connection) -> int:
    """Allocate a globally monotonic fencing token inside the transaction.

    Seeding considers the largest stored ``fencing_token`` rather than only
    the largest run ID so a lost or rewound counter can never reissue an old
    token. The counter update and increment remain part of the caller's
    transaction, so rollback releases the allocation.
    """

    row = execute_sql(
        connection,
        "SELECT COALESCE(MAX(fencing_token), 0) FROM agent_runs",
    ).fetchone()
    maximum = int(row[0]) if row is not None and row[0] is not None else 0

    database.bump_counter(
        connection,
        AGENT_RUN_FENCING_COUNTER,
        maximum + 1,
    )
    return database.allocate_counter(
        connection,
        AGENT_RUN_FENCING_COUNTER,
        "agent_runs",
    )


def insert_run(
    connection,
    *,
    run_id: int,
    card_id: int,
    agent_id: int,
    requested_by: int,
    idempotency_key: str,
    claim_state: str,
    fencing_token: int,
    lease_expires_at: int,
    heartbeat_at: int,
    created_at: int,
    updated_at: int,
) -> None:
    """Insert one claim row."""

    execute_sql(
        connection,
        """
        INSERT INTO agent_runs (
            id, card_id, agent_id, requested_by, idempotency_key,
            claim_state, fencing_token, lease_expires_at, heartbeat_at,
            created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            card_id,
            agent_id,
            requested_by,
            idempotency_key,
            claim_state,
            fencing_token,
            lease_expires_at,
            heartbeat_at,
            created_at,
            updated_at,
        ),
    )


def insert_event(
    connection,
    *,
    event_id: int,
    run_id: int | None,
    card_id: int,
    agent_id: int,
    actor_id: int | None,
    event: str,
    outcome: str,
    reason: str | None,
    created_at: int,
) -> None:
    """Append one sanitized audit event row."""

    execute_sql(
        connection,
        """
        INSERT INTO agent_run_events (
            id, run_id, card_id, agent_id, actor_id, event, outcome, reason,
            created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            run_id,
            card_id,
            agent_id,
            actor_id,
            event,
            outcome,
            reason,
            created_at,
        ),
    )


def update_run_recovered(
    connection,
    *,
    run_id: int,
    expected_fencing_token: int,
    now: int,
) -> int:
    """Compare-and-set a stale claimed run to ``expired``."""

    cursor = execute_sql(
        connection,
        """
        UPDATE agent_runs
        SET claim_state = 'expired', updated_at = ?
        WHERE id = ?
          AND claim_state = 'claimed'
          AND fencing_token = ?
          AND lease_expires_at <= ?
        """,
        (now, run_id, expected_fencing_token, now),
    )
    return cursor.rowcount
