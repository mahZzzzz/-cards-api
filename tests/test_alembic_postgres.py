"""Batch 3: PostgreSQL-compatible offline Alembic SQL generation.

These tests never open a PostgreSQL connection. They render the migration
offline and inspect the generated DDL.
"""

import io
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS = ROOT / "migrations"

APP_TABLES = (
    "agent_run_events",
    "agent_run_lifecycle",
    "agent_run_lifecycle_transitions",
    "agent_run_operation_intent_events",
    "agent_run_operation_intents",
    "agent_runs",
    "ai_usage",
    "cards",
    "comments",
    "counters",
    "login_attempts",
    "sessions",
    "users",
)


def offline_config(url: str) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", url)
    config.output_buffer = io.StringIO()
    return config


def offline_sql(url: str) -> str:
    config = offline_config(url)
    command.upgrade(config, "head", sql=True)
    return config.output_buffer.getvalue()


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user:secret@localhost/cards",
        "postgresql+psycopg://user:secret@localhost/cards",
        "postgres://user:secret@localhost/cards",
    ],
)
def test_postgresql_offline_sql_generates_the_full_schema(url):
    sql = offline_sql(url)

    for table in APP_TABLES:
        assert f"CREATE TABLE {table}" in sql

    assert sql.count("id BIGSERIAL") == 3
    assert "card_id BIGINT NOT NULL" in sql
    assert "user_id BIGINT NOT NULL" in sql
    assert "value BIGINT NOT NULL" in sql
    assert "window_started_at BIGINT NOT NULL" in sql
    assert "CHECK (role IN ('admin', 'member'))" in sql
    assert "REFERENCES cards (id)" in sql
    assert "REFERENCES users (id)" in sql
    assert "UNIQUE (username)" in sql
    assert "PRIMARY KEY (user_id, route)" in sql


def test_postgresql_offline_sql_adds_agent_run_tables_and_constraints():
    sql = offline_sql("postgresql+psycopg://user@localhost/cards")

    assert "CREATE TABLE agent_runs" in sql
    assert "CREATE TABLE agent_run_events" in sql
    assert "idempotency_key TEXT NOT NULL" in sql
    assert "UNIQUE (idempotency_key)" in sql
    assert (
        "CHECK (claim_state IN ('claimed', 'expired', 'released'))"
        in sql
    )
    for event_name in (
        "agent_run.claim.accepted",
        "agent_run.claim.replayed",
        "agent_run.claim.conflict",
        "agent_run.claim.rejected",
        "agent_run.claim.recovered",
    ):
        assert event_name in sql
    assert "CHECK (outcome IN ('success', 'failure'))" in sql
    assert (
        "CREATE UNIQUE INDEX ux_agent_runs_one_active_card "
        "ON agent_runs (card_id) WHERE claim_state = 'claimed'"
    ) in sql
    assert "FOREIGN KEY(card_id) REFERENCES cards (id)" in sql
    assert "FOREIGN KEY(agent_id) REFERENCES users (id)" in sql
    assert "FOREIGN KEY(requested_by) REFERENCES users (id)" in sql
    assert "FOREIGN KEY(run_id) REFERENCES agent_runs (id)" in sql
    assert "fencing_token BIGINT NOT NULL" in sql
    assert "lease_expires_at BIGINT NOT NULL" in sql
    assert "heartbeat_at BIGINT NOT NULL" in sql


def test_postgresql_offline_sql_has_no_sqlite_only_syntax():
    sql = offline_sql("postgresql+psycopg://user@localhost/cards")
    lowered = sql.casefold()

    assert "pragma" not in lowered
    assert "autoincrement" not in lowered
    assert "rowid" not in lowered
    assert "begin immediate" not in lowered


def test_postgresql_offline_sql_keeps_iso_text_timestamps():
    sql = offline_sql("postgresql+psycopg://user@localhost/cards")

    assert "created_at TEXT NOT NULL" in sql
    assert "expires_at TEXT NOT NULL" in sql
    assert "window_started_at TEXT NOT NULL" in sql


def test_online_postgresql_migrations_are_disabled():
    config = offline_config(
        "postgresql+psycopg://user:secret@localhost/cards"
    )

    with pytest.raises(RuntimeError, match="Online PostgreSQL"):
        command.upgrade(config, "head")


def test_postgresql_url_requires_a_database_name():
    with pytest.raises(RuntimeError, match="database name"):
        offline_sql("postgresql+psycopg://user@localhost/")


def test_unsupported_alembic_backend_is_rejected():
    with pytest.raises(RuntimeError, match="SQLite and PostgreSQL"):
        offline_sql("mysql://user:secret@localhost/cards")


def test_sqlite_offline_sql_still_generates(tmp_path):
    db_path = tmp_path / "offline.db"
    sql = offline_sql(f"sqlite:///{db_path.as_posix()}")

    assert "CREATE TABLE cards" in sql
    assert "CREATE TABLE ai_usage" in sql
    assert "id INTEGER" in sql
    assert "BIGSERIAL" not in sql
