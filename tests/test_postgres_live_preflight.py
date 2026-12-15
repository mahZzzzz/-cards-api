"""Batch B: live PostgreSQL startup preflight verification (explicit opt-in).

This module extends the Batch 2 live harness with the startup preflight added
in Batch B. Every test here is strictly read-only: the prepared
``cards_api_test`` database is probed, never written, created or altered, so
the suite is safe to run against the shared test database.

The same opt-in rules and the same manual command documented in
``tests/test_postgres_live.py`` apply; ordinary pytest runs skip this module
entirely and the preflight's rejection paths are covered offline with fakes in
``tests/test_postgres_preflight.py``.
"""

from __future__ import annotations

import pytest

import database
from app.sql import execute as execute_sql

# Reuse the Batch 2 harness: URL selection, opt-in/driver rules and the
# live_postgres backend guard fixture (target validation plus schema check).
import test_postgres_live as live
from test_postgres_live import live_postgres  # noqa: F401  (fixture wiring)

pytestmark = pytest.mark.skipif(
    live.skip_reason(
        live.configured_url(),
        live.opted_in(),
        live.driver_available(),
    )
    is not None,
    reason=(
        live.skip_reason(
            live.configured_url(),
            live.opted_in(),
            live.driver_available(),
        )
        or ""
    ),
)


def test_preflight_accepts_the_prepared_database(live_postgres):
    """The preflight must pass against the Alembic-prepared test database."""

    assert database.preflight_postgres() is None


def test_live_revision_matches_the_pinned_baseline(live_postgres):
    """The constant pinned offline must equal what the real server reports."""

    connection = database.get_connection()

    try:
        rows = execute_sql(
            connection,
            "SELECT version_num FROM alembic_version ORDER BY version_num",
        ).fetchall()
    finally:
        connection.close()

    assert [row[0] for row in rows] == [database.POSTGRES_BASELINE_REVISION]


def test_startup_initialization_is_read_only(live_postgres, monkeypatch):
    """initialize_database() against a real server must only probe SELECTs."""

    real_execute = database.execute_sql
    statements = []

    def recording_execute(connection, sql, *args, **kwargs):
        statements.append(sql)

        return real_execute(connection, sql, *args, **kwargs)

    monkeypatch.setattr(database, "execute_sql", recording_execute)

    assert database.initialize_database() is None

    # The preflight really talked to the server, and only read-only probes
    # were issued; no DDL or DML can have modified cards_api_test.
    assert statements
    assert all(
        statement.strip().upper().startswith("SELECT")
        for statement in statements
    )
