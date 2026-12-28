"""Step 6.4: deterministic tests for the SQLite to PostgreSQL migration.

Every test uses a temporary SQLite source and an in-memory fake target. No
PostgreSQL server, driver, network call or real ``cards.db`` is touched.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

import database
from app.data_migration import cli
from app.data_migration.engine import (
    migrate,
    redact_database_url,
    validate_target_url,
)
from app.data_migration.postgres import PostgresTarget, open_target
from app.data_migration.spec import (
    EXPECTED_ALEMBIC_REVISION,
    PROJECT_DATABASE,
    TABLES,
    TABLES_BY_NAME,
    MigrationVerificationError,
    SourceValidationError,
    TargetConfigurationError,
    TargetNotEmptyError,
    TargetValidationError,
    TargetWriteError,
    UnsafeSourceError,
    read_sqlite_snapshot,
)

ROOT = Path(__file__).resolve().parents[1]

# Test-only values. They are not real credentials, hashes or tokens.
TEST_PASSWORD_HASHES = (
    "scrypt$test-only-admin-hash",
    "scrypt$test-only-member-hash",
)
TEST_SESSION_HASH = "test-only-session-hash-" + "a" * 40

USERS = [
    (1, "admin", TEST_PASSWORD_HASHES[0], "admin", "2026-01-01T00:00:00+00:00"),
    (2, "member", TEST_PASSWORD_HASHES[1], "member", "2026-01-02T00:00:00+00:00"),
]
SESSIONS = [
    (TEST_SESSION_HASH, 1, "2026-12-31T00:00:00+00:00"),
]
CARDS = [
    (1, "First card", "", "spec", None, None),
    (3, "Third card", "Details", "in_progress", "member", None),
]
COMMENTS = [
    (1, 1, "admin", "First comment"),
    (2, 3, "member", "Second comment"),
]
COUNTERS = [
    ("next_card_id", 4),
    ("next_comment_id", 3),
]
LOGIN_ATTEMPTS = [
    ("ip:203.0.113.10:admin", 2, "2026-12-10T00:00:00+00:00", None),
]
AI_USAGE = [
    (1, "prd_preview", 1765000000, 3),
]


def _columns(table: str) -> str:
    spec = TABLES_BY_NAME[table]
    return ", ".join(f'"{name}"' for name in spec.column_names)


def _placeholders(table: str) -> str:
    return ", ".join("?" for _ in TABLES_BY_NAME[table].column_names)


def _write_rows(connection: sqlite3.Connection, table: str, rows) -> None:
    if not rows:
        return

    connection.executemany(
        f'INSERT INTO "{table}" ({_columns(table)}) '
        f"VALUES ({_placeholders(table)})",
        rows,
    )


def make_source(
    tmp_path: Path,
    monkeypatch,
    *,
    users=USERS,
    sessions=SESSIONS,
    cards=CARDS,
    comments=COMMENTS,
    counters=COUNTERS,
    login_attempts=LOGIN_ATTEMPTS,
    ai_usage=AI_USAGE,
    extra_sql=(),
    ignore_check_constraints: bool = False,
) -> Path:
    """Create an isolated legacy-schema SQLite source database."""

    source = tmp_path / "source.db"
    monkeypatch.setattr(database, "DB_PATH", source)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database.initialize_database()

    connection = sqlite3.connect(source)

    try:
        if ignore_check_constraints:
            connection.execute("PRAGMA ignore_check_constraints = ON")

        connection.execute("DELETE FROM counters")
        _write_rows(connection, "users", users)
        _write_rows(connection, "sessions", sessions)
        _write_rows(connection, "cards", cards)
        _write_rows(connection, "comments", comments)
        _write_rows(connection, "login_attempts", login_attempts)
        _write_rows(connection, "ai_usage", ai_usage)
        _write_rows(connection, "counters", counters)

        for statement in extra_sql:
            connection.execute(statement)

        connection.commit()
    finally:
        connection.close()

    return source


def sorted_rows(table: str, rows):
    spec = TABLES_BY_NAME[table]
    return sorted(rows, key=lambda row: tuple(row[i] for i in spec.key_indexes))


class FakeTarget:
    """In-memory target with real transaction staging and constraints."""

    def __init__(
        self,
        *,
        schema: bool = True,
        revision: str | None = EXPECTED_ALEMBIC_REVISION,
        missing_tables=(),
        missing_columns=None,
        rows=None,
        fail_insert_table: str | None = None,
        corrupt_insert_table: str | None = None,
        duplicate_on_insert: bool = False,
        on_lock=None,
    ):
        self.schema = schema
        self.revision = revision
        self.missing_tables = set(missing_tables)
        self.missing_columns = dict(missing_columns or {})
        self.committed_rows = {
            spec.name: [tuple(row) for row in (rows or {}).get(spec.name, [])]
            for spec in TABLES
        }
        self.staged_rows = None
        self.active = False
        self.fail_insert_table = fail_insert_table
        self.corrupt_insert_table = corrupt_insert_table
        self.duplicate_on_insert = duplicate_on_insert
        self.on_lock = on_lock
        self.insert_order = []
        self.sequences = {}
        self.lock_tables = None
        self.begin_count = 0
        self.commit_count = 0
        self.rollback_count = 0
        self.closed = False

    def describe(self) -> str:
        return "postgresql://user:***@fake/cards"

    def _view(self):
        if self.active:
            return self.staged_rows

        return self.committed_rows

    def get_revision(self):
        return self.revision

    def get_table_columns(self, table):
        if not self.schema or table in self.missing_tables:
            return None

        spec = TABLES_BY_NAME[table]
        missing = set(self.missing_columns.get(table, ()))
        return tuple(
            column
            for column in spec.column_names
            if column not in missing
        )

    def count_rows(self, table):
        return len(self._view()[table])

    def iter_rows(self, table, columns, order_by):
        spec = TABLES_BY_NAME[table]
        indexes = tuple(spec.column_names.index(name) for name in order_by)
        rows = sorted(
            self._view()[table],
            key=lambda row: tuple(row[i] for i in indexes),
        )
        return [tuple(row) for row in rows]

    def begin(self):
        assert not self.active
        self.active = True
        self.begin_count += 1
        self.staged_rows = {
            table: list(rows)
            for table, rows in self.committed_rows.items()
        }

    def stage_row(self, table, row):
        assert self.active
        self.staged_rows[table].append(tuple(row))

    def acquire_exclusive_lock(self, tables):
        assert self.active
        self.lock_tables = tuple(tables)

        if self.on_lock is not None:
            self.on_lock(self)

    def insert_rows(self, table, columns, rows):
        assert self.active

        if self.fail_insert_table == table:
            raise RuntimeError("simulated insert failure")

        self.insert_order.append(table)
        spec = TABLES_BY_NAME[table]
        key_indexes = spec.key_indexes
        existing = {
            tuple(row[index] for index in key_indexes)
            for row in self.staged_rows[table]
        }

        for raw_row in rows:
            row = tuple(raw_row)

            if self.duplicate_on_insert:
                raise RuntimeError("simulated duplicate key")

            if self.corrupt_insert_table == table and table == "cards":
                row = (row[0], "CORRUPTED") + row[2:]

            key = tuple(row[index] for index in key_indexes)

            if key in existing:
                raise RuntimeError("simulated unique constraint failure")

            existing.add(key)
            self.staged_rows[table].append(row)

    def set_sequence_next_value(self, table, column, next_value):
        assert self.active
        self.sequences[(table, column)] = next_value

    def commit(self):
        assert self.active
        self.committed_rows = self.staged_rows
        self.staged_rows = None
        self.active = False
        self.commit_count += 1

    def rollback(self):
        if not self.active:
            return

        self.staged_rows = None
        self.active = False
        self.rollback_count += 1

    def close(self):
        self.closed = True


def assert_target_matches_source(target: FakeTarget, source_rows):
    for spec in TABLES:
        assert sorted_rows(
            spec.name, target.committed_rows[spec.name]
        ) == sorted_rows(spec.name, source_rows[spec.name])


def test_successful_migration_preserves_ids_content_counters_and_sequences(
    tmp_path,
    monkeypatch,
):
    source = make_source(tmp_path, monkeypatch)
    snapshot = read_sqlite_snapshot(source)
    target = FakeTarget()

    report = migrate(source, target)

    assert report.committed is True
    assert report.dry_run is False
    assert report.target_checked is True
    assert report.revision == EXPECTED_ALEMBIC_REVISION
    assert report.row_counts == {
        "users": 2,
        "sessions": 1,
        "cards": 2,
        "comments": 2,
        "agent_runs": 0,
        "agent_run_events": 0,
        "agent_run_lifecycle": 0,
        "agent_run_lifecycle_transitions": 0,
        "agent_run_operation_intents": 0,
        "agent_run_operation_intent_events": 0,
        "counters": 2,
        "login_attempts": 1,
        "ai_usage": 1,
    }
    assert target.commit_count == 1
    assert target.rollback_count == 0
    assert target.begin_count == 1
    assert target.lock_tables == tuple(spec.name for spec in TABLES)
    assert target.insert_order == [spec.name for spec in TABLES]
    assert_target_matches_source(target, snapshot.rows)
    assert target.committed_rows["counters"] == sorted_rows(
        "counters", COUNTERS
    )
    assert target.sequences == {
        ("cards", "id"): 4,
        ("comments", "id"): 3,
        ("users", "id"): 3,
    }
    assert report.sequence_next_values == {
        "cards.id": 4,
        "comments.id": 3,
        "users.id": 3,
    }


def test_migration_preserves_password_hashes_and_session_hashes(
    tmp_path,
    monkeypatch,
):
    source = make_source(tmp_path, monkeypatch)
    target = FakeTarget()

    migrate(source, target)

    users = {
        row[1]: row for row in target.committed_rows["users"]
    }
    assert users["admin"][2] == TEST_PASSWORD_HASHES[0]
    assert users["member"][2] == TEST_PASSWORD_HASHES[1]
    assert target.committed_rows["sessions"][0][0] == TEST_SESSION_HASH


def test_dry_run_writes_nothing_to_the_target(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)
    target = FakeTarget()

    report = migrate(source, target, dry_run=True)

    assert report.dry_run is True
    assert report.committed is False
    assert report.target_checked is True
    assert report.row_counts["cards"] == 2
    assert target.begin_count == 0
    assert target.insert_order == []
    assert target.commit_count == 0
    assert target.rollback_count == 0
    assert target.sequences == {}
    assert all(not rows for rows in target.committed_rows.values())


def test_offline_dry_run_needs_no_target(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)

    report = migrate(source, None, dry_run=True)

    assert report.target_checked is False
    assert report.target is None
    assert "Target preflight: skipped" in report.to_text()


def test_write_mode_requires_a_target(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)

    with pytest.raises(TargetConfigurationError, match="target connection"):
        migrate(source, None)


def test_refuses_the_project_cards_db(tmp_path, monkeypatch):
    # Never open the real file: the guard must reject it by path first.
    with pytest.raises(UnsafeSourceError, match="real cards.db"):
        migrate(PROJECT_DATABASE, None, dry_run=True)


def test_source_is_never_modified(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)
    before = source.read_bytes()

    migrate(source, FakeTarget())

    assert source.read_bytes() == before


def test_empty_source_migrates_with_next_ids_at_one(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        users=[],
        sessions=[],
        cards=[],
        comments=[],
        login_attempts=[],
        ai_usage=[],
        counters=[("next_card_id", 1), ("next_comment_id", 1)],
    )
    target = FakeTarget()

    report = migrate(source, target)

    assert report.committed is True
    assert report.row_counts["counters"] == 2
    assert all(
        count == 0
        for table, count in report.row_counts.items()
        if table != "counters"
    )
    assert target.sequences == {
        ("cards", "id"): 1,
        ("comments", "id"): 1,
        ("users", "id"): 1,
    }


def test_report_text_contains_no_stored_secrets(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)
    target = FakeTarget()

    text = migrate(source, target, dry_run=True).to_text()

    assert "DRY RUN" in text
    for secret in (*TEST_PASSWORD_HASHES, TEST_SESSION_HASH, "203.0.113.10"):
        assert secret not in text


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user@localhost/cards",
        "postgres://user@localhost/cards",
        "postgresql+psycopg://user@localhost/cards",
        "postgresql:///cards",
        "postgresql://user@localhost:5432/cards?sslmode=require",
    ],
)
def test_accepts_postgresql_target_urls(url):
    assert validate_target_url(url) == url


@pytest.mark.parametrize(
    ("url", "fragment"),
    [
        ("sqlite:///cards.db", "PostgreSQL"),
        ("mysql://user:topsecret@localhost/cards", "PostgreSQL"),
        ("postgresql://user@localhost/", "database name"),
        ("postgresql://user@localhost:notaport/cards", "port"),
        ("postgresql://user@localhost/cards#fragment", "fragment"),
        ("", "required"),
    ],
)
def test_rejects_invalid_target_urls_without_echoing_secrets(url, fragment):
    with pytest.raises(TargetConfigurationError) as error:
        validate_target_url(url)

    message = str(error.value)
    assert fragment in message
    assert "topsecret" not in message


def test_redacts_target_password_and_query():
    redacted = redact_database_url(
        "postgresql://user:topsecret@localhost:5432/cards?sslmode=require"
    )

    assert redacted == "postgresql://user:***@localhost:5432/cards?<redacted>"
    assert "topsecret" not in redacted
    assert "sslmode" not in redacted


def test_expected_revision_matches_the_alembic_head():
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    script = ScriptDirectory.from_config(config)

    assert script.get_current_head() == EXPECTED_ALEMBIC_REVISION


def test_open_target_reports_a_missing_driver(monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)

    with pytest.raises(TargetConfigurationError, match="psycopg"):
        open_target("postgresql://user:topsecret@localhost/cards")


def test_target_without_alembic_revision_is_rejected(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)

    with pytest.raises(TargetValidationError, match="not prepared by Alembic"):
        migrate(source, FakeTarget(revision=None))


def test_target_with_wrong_revision_is_rejected(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)

    with pytest.raises(TargetValidationError, match="does not match|expected"):
        migrate(source, FakeTarget(revision="0000_old"))


def test_target_missing_a_table_is_rejected(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)

    with pytest.raises(TargetValidationError, match="missing table"):
        migrate(source, FakeTarget(missing_tables={"comments"}))


def test_target_missing_columns_is_rejected(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)

    with pytest.raises(TargetValidationError, match="missing columns"):
        migrate(
            source,
            FakeTarget(missing_columns={"cards": ("assignee",)}),
        )


def test_nonempty_target_is_rejected_before_writing(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)
    target = FakeTarget(
        rows={"cards": [(9, "Existing", "", "spec", None, None)]}
    )

    with pytest.raises(TargetNotEmptyError, match="cards=1"):
        migrate(source, target)

    assert target.begin_count == 0
    assert target.insert_order == []
    assert target.commit_count == 0


def test_target_emptiness_is_rechecked_under_the_exclusive_lock(
    tmp_path,
    monkeypatch,
):
    source = make_source(tmp_path, monkeypatch)

    def concurrent_writer(target):
        target.stage_row("cards", (99, "Concurrent", "", "spec", None, None))

    target = FakeTarget(on_lock=concurrent_writer)

    with pytest.raises(TargetNotEmptyError, match="cards=1"):
        migrate(source, target)

    assert target.rollback_count == 1
    assert target.commit_count == 0
    assert all(not rows for rows in target.committed_rows.values())


def test_insert_failure_rolls_back_the_whole_import(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)
    target = FakeTarget(fail_insert_table="comments")

    with pytest.raises(RuntimeError, match="simulated insert failure"):
        migrate(source, target)

    assert target.rollback_count == 1
    assert target.commit_count == 0
    assert all(not rows for rows in target.committed_rows.values())


def test_duplicate_key_failure_rolls_back_the_whole_import(
    tmp_path,
    monkeypatch,
):
    source = make_source(tmp_path, monkeypatch)
    target = FakeTarget(duplicate_on_insert=True)

    with pytest.raises(RuntimeError, match="simulated duplicate key"):
        migrate(source, target)

    assert target.rollback_count == 1
    assert target.commit_count == 0
    assert all(not rows for rows in target.committed_rows.values())


def test_verification_failure_rolls_back_and_reports_no_values(
    tmp_path,
    monkeypatch,
):
    source = make_source(tmp_path, monkeypatch)
    target = FakeTarget(corrupt_insert_table="cards")

    with pytest.raises(MigrationVerificationError) as error:
        migrate(source, target)

    message = str(error.value)
    assert "cards" in message
    assert "CORRUPTED" not in message
    assert "First card" not in message
    assert target.rollback_count == 1
    assert target.commit_count == 0
    assert target.sequences == {}
    assert all(not rows for rows in target.committed_rows.values())


def test_orphan_comment_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        comments=COMMENTS + [(3, 99, "admin", "Orphan")],
    )

    with pytest.raises(SourceValidationError, match="orphaned"):
        migrate(source, None, dry_run=True)


def test_orphan_session_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        sessions=SESSIONS + [("test-only-orphan-session", 99, "2026-12-31")],
    )

    with pytest.raises(SourceValidationError, match="orphaned"):
        migrate(source, None, dry_run=True)


def test_orphan_ai_usage_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        ai_usage=AI_USAGE + [(99, "assistant", 1765000000, 1)],
    )

    with pytest.raises(SourceValidationError, match="orphaned"):
        migrate(source, None, dry_run=True)


def test_inconsistent_card_counter_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        counters=[("next_card_id", 2), ("next_comment_id", 3)],
    )

    with pytest.raises(SourceValidationError, match="next_card_id"):
        migrate(source, None, dry_run=True)


def test_missing_counter_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        counters=[("next_comment_id", 3)],
    )

    with pytest.raises(SourceValidationError, match="next_card_id"):
        migrate(source, None, dry_run=True)


def test_unexpected_source_table_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        extra_sql=(
            "CREATE TABLE unexpected (id INTEGER PRIMARY KEY, value TEXT)",
        ),
    )

    with pytest.raises(SourceValidationError, match="unexpected"):
        migrate(source, None, dry_run=True)


def test_extra_source_column_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        extra_sql=("ALTER TABLE cards ADD COLUMN legacy_note TEXT",),
    )

    with pytest.raises(SourceValidationError, match="unexpected columns"):
        migrate(source, None, dry_run=True)


def test_invalid_card_status_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        cards=[(1, "Bad status", "", "blocked", None, None)],
        comments=[],
    )

    with pytest.raises(SourceValidationError, match="status"):
        migrate(source, None, dry_run=True)


def test_invalid_user_role_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        users=[(1, "owner", TEST_PASSWORD_HASHES[0], "owner", "2026-01-01")],
        sessions=[],
        comments=[],
        ai_usage=[],
        counters=[("next_card_id", 4), ("next_comment_id", 3)],
        ignore_check_constraints=True,
    )

    with pytest.raises(SourceValidationError, match="role"):
        migrate(source, None, dry_run=True)


def test_wrong_column_type_is_rejected(tmp_path, monkeypatch):
    source = make_source(
        tmp_path,
        monkeypatch,
        login_attempts=[
            ("ip:203.0.113.10:admin", "many", "2026-12-10", None)
        ],
    )

    with pytest.raises(SourceValidationError, match="must be an integer"):
        migrate(source, None, dry_run=True)


def test_cli_dry_run_is_offline_and_redacts_credentials(
    tmp_path,
    monkeypatch,
    capsys,
):
    source = make_source(tmp_path, monkeypatch)

    exit_code = cli.main(
        [
            "--source",
            str(source),
            "--target-url",
            "postgresql://user:topsecret@localhost/cards",
            "--dry-run",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "DRY RUN" in captured.out
    assert "cards: 2" in captured.out
    assert "topsecret" not in captured.out
    assert "topsecret" not in captured.err
    assert captured.err == ""


def test_cli_refuses_the_project_cards_db(capsys):
    exit_code = cli.main(
        [
            "--source",
            str(PROJECT_DATABASE),
            "--target-url",
            "postgresql://user:topsecret@localhost/cards",
            "--dry-run",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "real cards.db" in captured.err
    assert "topsecret" not in captured.out + captured.err


def test_cli_rejects_a_sqlite_target(capsys, tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)

    exit_code = cli.main(
        [
            "--source",
            str(source),
            "--target-url",
            "sqlite:///target.db",
            "--dry-run",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "PostgreSQL" in captured.err


class StubCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rows = []
        self.closed = False

    def execute(self, sql, params=()):
        if self.connection.fail_execute:
            raise RuntimeError("driver message with a secret value")

        self.connection.executed.append((sql, params))
        self.rows = (
            self.connection.results.pop(0)
            if self.connection.results
            else []
        )

    def executemany(self, sql, rows):
        if self.connection.fail_executemany:
            raise RuntimeError("driver message with a token hash")

        self.connection.executed_many.append((sql, [tuple(row) for row in rows]))

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)

    def close(self):
        self.closed = True


class StubPsycopgConnection:
    def __init__(self):
        self.autocommit = True
        self.results = []
        self.executed = []
        self.executed_many = []
        self.fail_execute = False
        self.fail_executemany = False
        self.commit_count = 0
        self.rollback_count = 0
        self.closed = False

    def cursor(self):
        return StubCursor(self)

    def commit(self):
        self.commit_count += 1

    def rollback(self):
        self.rollback_count += 1

    def close(self):
        self.closed = True


def PostgresTargetForTest(connection):
    return PostgresTarget(
        connection,
        "postgresql://user:***@localhost/cards",
    )


def test_postgres_adapter_starts_an_explicit_transaction():
    connection = StubPsycopgConnection()
    target = PostgresTargetForTest(connection)

    target.begin()

    assert connection.rollback_count == 1
    assert connection.autocommit is False


def test_postgres_adapter_locks_all_tables_exclusively():
    connection = StubPsycopgConnection()
    target = PostgresTargetForTest(connection)

    target.acquire_exclusive_lock(("users", "cards"))

    sql, params = connection.executed[0]
    assert 'LOCK TABLE "users", "cards" IN EXCLUSIVE MODE' in sql
    assert params == ()


def test_postgres_adapter_uses_binary_collation_for_text_order():
    connection = StubPsycopgConnection()
    target = PostgresTargetForTest(connection)

    list(
        target.iter_rows(
            "login_attempts",
            ("attempt_key", "failed_count"),
            ("attempt_key", "failed_count"),
        )
    )

    sql, _ = connection.executed[0]
    assert '"attempt_key" COLLATE "C"' in sql
    assert '"failed_count" COLLATE "C"' not in sql


def test_postgres_adapter_inserts_with_psycopg_placeholders():
    connection = StubPsycopgConnection()
    target = PostgresTargetForTest(connection)

    target.insert_rows(
        "cards",
        ("id", "title", "description", "status", "assignee"),
        [(1, "Title", "", "spec", None)],
    )

    sql, rows = connection.executed_many[0]
    assert 'INSERT INTO "cards"' in sql
    assert sql.count("%s") == 5
    assert rows == [(1, "Title", "", "spec", None)]


def test_postgres_adapter_does_not_echo_insert_driver_detail():
    connection = StubPsycopgConnection()
    connection.fail_executemany = True
    target = PostgresTargetForTest(connection)

    with pytest.raises(TargetWriteError) as error:
        target.insert_rows(
            "sessions",
            ("token_hash", "user_id", "expires_at"),
            [(TEST_SESSION_HASH, 1, "2026-12-31")],
        )

    assert "token hash" not in str(error.value)
    assert TEST_SESSION_HASH not in str(error.value)


def test_postgres_adapter_reads_revision_and_columns():
    connection = StubPsycopgConnection()
    connection.results = [
        [("0001_initial",)],
        [("id",), ("title",)],
        [(3,)],
    ]
    target = PostgresTargetForTest(connection)

    assert target.get_revision() == "0001_initial"
    assert target.get_table_columns("cards") == ("id", "title")
    assert target.count_rows("cards") == 3


def test_postgres_adapter_missing_alembic_table_returns_none():
    connection = StubPsycopgConnection()
    connection.fail_execute = True
    target = PostgresTargetForTest(connection)

    assert target.get_revision() is None
    assert connection.rollback_count == 1


def test_postgres_adapter_advances_the_serial_sequence():
    connection = StubPsycopgConnection()
    connection.results = [[(4,)]]
    target = PostgresTargetForTest(connection)

    target.set_sequence_next_value("cards", "id", 4)

    sql, params = connection.executed[0]
    assert "setval" in sql
    assert "pg_get_serial_sequence" in sql
    assert params == ("cards", "id", 4)


def test_postgres_adapter_commit_rollback_and_close():
    connection = StubPsycopgConnection()
    target = PostgresTargetForTest(connection)

    target.commit()
    target.rollback()
    target.close()

    assert connection.commit_count == 1
    assert connection.rollback_count == 1
    assert connection.closed is True

def test_postgres_adapter_commit_failure_does_not_claim_rollback():
    class FailingCommitConnection(StubPsycopgConnection):
        def commit(self):
            raise ConnectionError("connection lost during commit")

    target = PostgresTargetForTest(FailingCommitConnection())

    with pytest.raises(TargetWriteError) as error:
        target.commit()

    assert "nothing was committed" not in str(error.value).lower()

