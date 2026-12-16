"""Step 2: Alembic baseline schema parity and revision detection.

Every test targets a temporary SQLite database. The project's real cards.db is
never migrated, stamped, or modified.
"""

import re
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

import database

ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS = ROOT / "migrations"

APP_TABLES = {
    "ai_usage",
    "cards",
    "comments",
    "counters",
    "login_attempts",
    "sessions",
    "users",
}


def sqlite_url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def alembic_config(db_path: Path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", sqlite_url(db_path))
    return config


def legacy_database(tmp_path, monkeypatch) -> Path:
    db_path = tmp_path / "legacy.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.initialize_database()
    return db_path


def query_all(db_path: Path, sql: str, params=()):
    connection = sqlite3.connect(db_path)

    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def app_tables(db_path: Path) -> list[str]:
    rows = query_all(
        db_path,
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
        """,
    )

    return [row[0] for row in rows if row[0] in APP_TABLES]


def table_info(db_path: Path, table: str):
    return query_all(db_path, f'PRAGMA table_info("{table}")')


def foreign_keys(db_path: Path, table: str):
    rows = query_all(db_path, f'PRAGMA foreign_key_list("{table}")')

    return sorted(
        (row[2], row[3], row[4], row[5], row[6], row[7])
        for row in rows
    )


def indexes(db_path: Path, table: str):
    connection = sqlite3.connect(db_path)

    try:
        result = []

        for row in connection.execute(f'PRAGMA index_list("{table}")'):
            name = row[1]
            unique = row[2]
            origin = row[3]
            partial = row[4]
            columns = tuple(
                info[2]
                for info in connection.execute(
                    f'PRAGMA index_info("{name}")'
                )
            )
            result.append((origin, unique, partial, columns))

        return sorted(result)
    finally:
        connection.close()


def check_constraints(db_path: Path, table: str) -> list[str]:
    rows = query_all(
        db_path,
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    )

    if not rows or not rows[0][0]:
        return []

    return sorted(
        re.sub(r"\s+", " ", match).strip().casefold()
        for match in re.findall(
            r"CHECK\s*\((.*?)\)",
            rows[0][0],
            flags=re.IGNORECASE | re.DOTALL,
        )
    )


def schema_signature(db_path: Path):
    signature = {}

    for table in app_tables(db_path):
        signature[table] = {
            "columns": table_info(db_path, table),
            "foreign_keys": foreign_keys(db_path, table),
            "indexes": indexes(db_path, table),
            "checks": check_constraints(db_path, table),
        }

    return signature


def current_revision(db_path: Path):
    engine = create_engine(sqlite_url(db_path), poolclass=NullPool)

    try:
        with engine.connect() as connection:
            return MigrationContext.configure(
                connection
            ).get_current_revision()
    finally:
        engine.dispose()


def test_alembic_baseline_matches_legacy_schema(tmp_path, monkeypatch):
    legacy = legacy_database(tmp_path, monkeypatch)
    migrated = tmp_path / "migrated.db"

    command.upgrade(alembic_config(migrated), "head")

    assert app_tables(migrated) == sorted(APP_TABLES)
    assert schema_signature(migrated) == schema_signature(legacy)


def test_upgrade_records_the_head_revision(tmp_path):
    db_path = tmp_path / "upgrade.db"
    config = alembic_config(db_path)

    command.upgrade(config, "head")

    assert current_revision(db_path) == "0003_assignee_identity"

    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["0003_assignee_identity"]
    assert script.get_current_head() == "0003_assignee_identity"


def test_downgrade_base_removes_application_tables(tmp_path):
    db_path = tmp_path / "downgrade.db"
    config = alembic_config(db_path)

    command.upgrade(config, "head")
    command.downgrade(config, "base")

    assert app_tables(db_path) == []
    assert current_revision(db_path) is None


def test_upgrade_downgrade_upgrade_round_trip(tmp_path):
    db_path = tmp_path / "round-trip.db"
    config = alembic_config(db_path)

    command.upgrade(config, "head")
    first = schema_signature(db_path)

    command.downgrade(config, "base")
    command.upgrade(config, "head")

    assert schema_signature(db_path) == first
    assert current_revision(db_path) == "0003_assignee_identity"


def test_stamp_adopts_an_existing_legacy_database(tmp_path, monkeypatch):
    legacy = legacy_database(tmp_path, monkeypatch)
    before = schema_signature(legacy)

    command.stamp(alembic_config(legacy), "head")

    assert current_revision(legacy) == "0003_assignee_identity"
    assert schema_signature(legacy) == before


def test_alembic_ini_has_no_default_database_url():
    config = Config(str(ALEMBIC_INI))

    assert (config.get_main_option("sqlalchemy.url") or "") == ""


def test_migration_requires_an_explicit_url(tmp_path):
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", "")

    with pytest.raises(RuntimeError, match="No database URL"):
        command.upgrade(config, "head")


def test_online_postgresql_migration_is_disabled_before_connecting(
    tmp_path,
):
    config = alembic_config(tmp_path / "unused.db")
    config.set_main_option(
        "sqlalchemy.url",
        "postgresql://user:secret@localhost/cards",
    )

    with pytest.raises(RuntimeError, match="Online PostgreSQL"):
        command.upgrade(config, "head")


def test_migration_refuses_the_project_cards_db(tmp_path):
    config = alembic_config(tmp_path / "unused.db")
    config.set_main_option(
        "sqlalchemy.url",
        sqlite_url(ROOT / "cards.db"),
    )

    with pytest.raises(RuntimeError, match="real cards.db"):
        command.upgrade(config, "head")


def test_migrated_schema_keeps_sqlite_id_semantics(tmp_path):
    db_path = tmp_path / "ids.db"
    command.upgrade(alembic_config(db_path), "head")

    connection = sqlite3.connect(db_path)

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        card = connection.execute(
            """
            INSERT INTO cards (id, title, status)
            VALUES (7, 'Explicit id', 'spec')
            """
        )
        assert card.lastrowid == 7

        user = connection.execute(
            """
            INSERT INTO users (
                username, password_hash, role, created_at
            )
            VALUES ('member', 'hash', 'member', '2026-01-01')
            """
        )
        assert user.lastrowid == 1

        connection.execute(
            """
            INSERT INTO comments (id, card_id, author, text)
            VALUES (1, 7, 'member', 'Comment')
            """
        )
        connection.commit()
    finally:
        connection.close()

    assert query_all(db_path, "SELECT id FROM cards") == [(7,)]
    assert query_all(db_path, "SELECT id FROM users") == [(1,)]


def test_migrated_schema_enforces_foreign_keys(tmp_path):
    db_path = tmp_path / "foreign-keys.db"
    command.upgrade(alembic_config(db_path), "head")

    connection = sqlite3.connect(db_path)

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO comments (id, card_id, author, text)
                VALUES (1, 999, 'member', 'Orphan')
                """
            )
    finally:
        connection.close()
