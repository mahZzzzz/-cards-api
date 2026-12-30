
import os
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from app.postgres_adapter import PostgresConnection
from app.sql import backend_for, execute as execute_sql

DB_PATH = Path(__file__).resolve().parent / "cards.db"

CARD_COUNTER = "next_card_id"
COMMENT_COUNTER = "next_comment_id"
AGENT_RUN_COUNTER = "next_agent_run_id"
AGENT_RUN_EVENT_COUNTER = "next_agent_run_event_id"
AGENT_RUN_FENCING_COUNTER = "agent_run_fencing_token"

# Keep rate-limit storage bounded even under username/IP spraying.
LOGIN_ATTEMPT_MAX_ROWS = 10_000

# Separate from login_attempts: AI quotas must never lock out logins.
AI_USAGE_MAX_ROWS = 10_000

# Database backend selection.
#
# SQLite remains the default. DATABASE_URL is optional, validated when a
# connection is requested, and never silently falls back to SQLite.
# PostgreSQL opens a connection only when explicitly selected and its pinned
# psycopg driver is installed. PostgreSQL schema creation is never automatic:
# it stays an explicit Alembic operation. When PostgreSQL is selected, startup
# runs a read-only preflight (preflight_postgres) instead, so an unavailable
# or incompatible database fails clearly before the application serves data.

SQLITE_BACKEND = "sqlite"
POSTGRESQL_BACKEND = "postgresql"

SUPPORTED_SQLITE_SCHEMES = frozenset({"sqlite"})
SUPPORTED_POSTGRES_SCHEMES = frozenset(
    {"postgres", "postgresql", "postgresql+psycopg"}
)

# Explicit opt-in for future PostgreSQL integration tests. Ordinary pytest
# runs must never open a PostgreSQL connection by accident.
ALLOW_POSTGRES_IN_TESTS_ENV = "DATABASE_ALLOW_POSTGRES_IN_TESTS"

# Startup preflight expectations for a PostgreSQL-backed application. The
# revision must match the single Alembic head and the table list must match
# the Alembic baseline (and the SQLite bootstrap tables created below).
# tests/test_postgres_preflight.py pins both to their authoritative sources so
# a future migration cannot drift silently.
# Batch A advanced the head to 0002_agent_role (users.role CHECK accepts
# 'agent'); Batch B advanced it to 0003_assignee_identity (cards.assignee_id
# FK to users.id); C1d-1b advanced it to 0004_agent_runs (additive claim and
# sanitized audit tables); C5b advanced it to 0005_agent_lifecycle_persistence
# (additive lifecycle state and transition audit tables); C6b advances it to
# 0006_agent_operation_intent (additive operation-intent and sanitized audit
# tables); C7b advances it to 0007_agent_operation_intent_hardening (closed
# reason and fingerprint CHECK constraints). A PostgreSQL target must have the
# reviewed offline SQL through head applied before this build will boot
# against it.
POSTGRES_BASELINE_REVISION = "0007_agent_operation_intent_hardening"

ALEMBIC_VERSION_TABLE = "alembic_version"

POSTGRES_REQUIRED_TABLES = (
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

# Upper bound for one PostgreSQL connection attempt, in seconds. libpq waits
# indefinitely by default, so an unreachable host would otherwise occupy a
# request worker thread (or stall the startup preflight) on every operation.
# Statements already running on an established connection are unaffected.
POSTGRES_CONNECT_TIMEOUT_SECONDS = 10


class DatabaseConfigurationError(RuntimeError):
    """The selected database configuration is invalid or unsupported."""


class PostgresInTestsError(DatabaseConfigurationError):
    """A pytest run tried to use the PostgreSQL backend."""


class PostgresBackendUnavailable(DatabaseConfigurationError):
    """PostgreSQL is configured but its runtime driver is unavailable."""


class PostgresPreflightError(DatabaseConfigurationError):
    """The configured PostgreSQL database is missing or not the Cards schema."""


class UserAlreadyExistsError(Exception):
    """A user with the requested username already exists."""


@dataclass(frozen=True)
class DatabaseConfig:
    """Validated backend selection for one connection attempt."""

    backend: str
    sqlite_path: Path | None = None
    url: str | None = None


try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - python-dotenv is a dependency
    load_dotenv = None

if load_dotenv is not None:
    # Do not depend on llm.py being imported first: configuration must be
    # available whichever module imports database first. Real environment
    # variables take precedence over .env values.
    load_dotenv()


def _sqlite_config(path: Path) -> DatabaseConfig:
    return DatabaseConfig(backend=SQLITE_BACKEND, sqlite_path=Path(path))


def _require_hierarchical_url(raw: str, scheme: str) -> None:
    if not raw.casefold().startswith(f"{scheme}://"):
        raise DatabaseConfigurationError(
            "DATABASE_URL must use the form scheme://..., for example "
            "sqlite:///cards.db or postgresql://user@host/database."
        )


def _parse_sqlite_url(parsed) -> DatabaseConfig:
    if parsed.netloc:
        raise DatabaseConfigurationError(
            "DATABASE_URL sqlite URLs must not include a host."
        )

    if parsed.query or parsed.fragment:
        raise DatabaseConfigurationError(
            "DATABASE_URL sqlite URLs must not include query or fragment "
            "parts."
        )

    path_text = unquote(parsed.path)

    if path_text.startswith("/"):
        # Follow the sqlite URL convention: sqlite:///cards.db is relative,
        # sqlite:////var/lib/cards.db is absolute, and sqlite:///C:/cards.db
        # is a Windows absolute path.
        path_text = path_text[1:]

    if not path_text:
        raise DatabaseConfigurationError(
            "DATABASE_URL sqlite URLs must name a file path, for example "
            "sqlite:///cards.db."
        )

    if path_text == ":memory:":
        raise DatabaseConfigurationError(
            "DATABASE_URL must not select in-memory SQLite; this application "
            "opens a new connection for every operation."
        )

    return _sqlite_config(Path(path_text))


def _parse_postgres_url(raw: str, parsed) -> DatabaseConfig:
    try:
        parsed.port
    except ValueError as error:
        raise DatabaseConfigurationError(
            "DATABASE_URL has an invalid port."
        ) from error

    if not parsed.path.strip("/"):
        raise DatabaseConfigurationError(
            "DATABASE_URL PostgreSQL URLs must include a database name."
        )

    return DatabaseConfig(backend=POSTGRESQL_BACKEND, url=raw)


def _postgres_driver_url(url: str) -> str:
    """Return a URL string the psycopg driver accepts.

    ``postgres://`` and the SQLAlchemy-style ``postgresql+psycopg://`` are
    accepted by configuration; psycopg expects the plain ``postgresql://``
    scheme.
    """

    for prefix in ("postgresql+psycopg://", "postgres://"):
        if url.casefold().startswith(prefix):
            return "postgresql://" + url[len(prefix):]

    return url


def parse_database_url(value: str | None) -> DatabaseConfig:
    """Validate DATABASE_URL and return the selected backend.

    An unset or blank value selects SQLite at the current ``DB_PATH``. Invalid
    or unsupported URLs raise instead of silently falling back to SQLite.
    """

    if value is None or not value.strip():
        return _sqlite_config(DB_PATH)

    raw = value.strip()

    try:
        parsed = urlsplit(raw)
    except ValueError as error:
        raise DatabaseConfigurationError(
            "DATABASE_URL is not a valid URL."
        ) from error

    scheme = parsed.scheme.lower()

    if not scheme:
        raise DatabaseConfigurationError(
            "DATABASE_URL must include a scheme, for example "
            "sqlite:///cards.db or postgresql://user@host/database."
        )

    if scheme in SUPPORTED_SQLITE_SCHEMES:
        _require_hierarchical_url(raw, scheme)
        return _parse_sqlite_url(parsed)

    if scheme in SUPPORTED_POSTGRES_SCHEMES:
        _require_hierarchical_url(raw, scheme)
        return _parse_postgres_url(raw, parsed)

    raise DatabaseConfigurationError(
        f"Unsupported DATABASE_URL scheme {parsed.scheme!r}. Supported "
        "schemes are sqlite, postgres, postgresql and postgresql+psycopg."
    )


def get_database_config() -> DatabaseConfig:
    """Resolve DATABASE_URL lazily so tests can patch ``DB_PATH``."""

    return parse_database_url(os.environ.get("DATABASE_URL"))


def _running_under_pytest() -> bool:
    return (
        "PYTEST_CURRENT_TEST" in os.environ
        or "pytest" in sys.modules
    )


def _postgres_tests_allowed() -> bool:
    value = os.environ.get(ALLOW_POSTGRES_IN_TESTS_ENV, "")
    return value.strip().casefold() in {"1", "true", "yes", "on"}


def _ensure_postgres_allowed() -> None:
    if _running_under_pytest() and not _postgres_tests_allowed():
        raise PostgresInTestsError(
            "Refusing to use a PostgreSQL DATABASE_URL during pytest. "
            "Ordinary tests must run on isolated SQLite. Set "
            f"{ALLOW_POSTGRES_IN_TESTS_ENV}=1 only for explicit PostgreSQL "
            "integration tests."
        )


def _open_postgres_connection(url: str):
    """Open a psycopg connection and expose it through the DB-API adapter.

    The driver is imported lazily so SQLite runs never need psycopg. Neither
    the URL nor driver error text is echoed, because connection errors can
    contain deployment details. The connect attempt is bounded by
    ``POSTGRES_CONNECT_TIMEOUT_SECONDS`` so request-path workers and the
    startup preflight cannot hang indefinitely on an unreachable host.
    """

    try:
        import psycopg
    except ImportError as error:
        raise PostgresBackendUnavailable(
            "DATABASE_URL selects PostgreSQL, but the psycopg driver is not "
            "installed. Install the pinned dependency from requirements.txt "
            'with: python -m pip install "psycopg[binary]".'
        ) from error

    try:
        raw_connection = psycopg.connect(
            _postgres_driver_url(url),
            connect_timeout=POSTGRES_CONNECT_TIMEOUT_SECONDS,
        )
    except Exception as error:
        raise DatabaseConfigurationError(
            "Could not open the configured PostgreSQL connection "
            f"({type(error).__name__}). Verify the server, database name and "
            "credentials outside the application; the URL is not echoed."
        ) from error

    return PostgresConnection(raw_connection)


def get_connection():
    """Open a connection for the configured backend.

    SQLite remains the default. PostgreSQL is used only when DATABASE_URL
    explicitly selects it and the psycopg driver is installed; the returned
    adapter translates placeholders, commits/rolls back and closes through the
    same DB-API surface as sqlite3.
    """

    config = get_database_config()

    if config.backend == POSTGRESQL_BACKEND:
        _ensure_postgres_allowed()
        connection = _open_postgres_connection(config.url)
        return _configure_connection(connection, config.backend)

    connection = sqlite3.connect(config.sqlite_path)
    connection.row_factory = sqlite3.Row
    return _configure_connection(connection, config.backend)


def _configure_connection(connection, backend: str):
    """Apply backend-specific connection settings.

    SQLite needs foreign-key enforcement enabled per connection. PostgreSQL
    enforces foreign keys by default, so a PostgreSQL connection must never
    receive SQLite-only PRAGMA statements.
    """

    if backend == SQLITE_BACKEND:
        execute_sql(connection, "PRAGMA foreign_keys = ON")

    return connection


def _begin_sqlite_write(connection):
    """Take SQLite's write lock before a read-modify-write sequence.

    Deferred transactions can fail when a transaction that has already read
    tries to upgrade to a writer while another process holds the lock.
    ``BEGIN IMMEDIATE`` avoids that upgrade race. PostgreSQL relies on
    row-level locks and explicit advisory locks instead.
    """

    if backend_for(connection) != SQLITE_BACKEND:
        return

    if not connection.in_transaction:
        execute_sql(connection, "BEGIN IMMEDIATE")


def _seed_counter(connection, name: str, table: str):
    """Ensure a counter is at least one greater than the largest stored ID.

    The comparison and update happen in one UPSERT so concurrent
    initialisation can only raise a counter, never rewind it.
    """

    _begin_sqlite_write(connection)

    maximum = execute_sql(
        connection,
        f"SELECT COALESCE(MAX(id), 0) FROM {table}"
    ).fetchone()[0]
    minimum = maximum + 1

    execute_sql(
        connection,
        """
        INSERT INTO counters (name, value)
        VALUES (?, ?)
        ON CONFLICT(name) DO UPDATE SET
            value = CASE
                WHEN counters.value < excluded.value
                THEN excluded.value
                ELSE counters.value
            END
        """,
        (name, minimum),
    )


def _bump_counter(connection, name: str, minimum: int):
    """Raise a counter to at least the supplied minimum value.

    This is a single monotonic UPSERT, so concurrent writers never overwrite
    a larger value with a smaller one.
    """

    execute_sql(
        connection,
        """
        INSERT INTO counters (name, value)
        VALUES (?, ?)
        ON CONFLICT(name) DO UPDATE SET
            value = CASE
                WHEN counters.value < excluded.value
                THEN excluded.value
                ELSE counters.value
            END
        """,
        (name, minimum),
    )


_SQLITE_SUPPORTS_RETURNING = sqlite3.sqlite_version_info >= (3, 35, 0)


def _allocate_counter(connection, name: str, table: str) -> int:
    """Atomically claim and return the next ID for a counter.

    The increment and read are one statement on PostgreSQL and on SQLite
    versions that support ``RETURNING``. Older SQLite versions perform the
    increment and read inside the write transaction opened by
    :func:`_seed_counter`, which is equally serialised.
    """

    _seed_counter(connection, name, table)

    if (
        backend_for(connection) == SQLITE_BACKEND
        and not _SQLITE_SUPPORTS_RETURNING
    ):
        execute_sql(
            connection,
            "UPDATE counters SET value = value + 1 WHERE name = ?",
            (name,),
        )
        value = execute_sql(
            connection,
            "SELECT value FROM counters WHERE name = ?",
            (name,),
        ).fetchone()[0]
        return value - 1

    row = execute_sql(
        connection,
        """
        UPDATE counters
        SET value = value + 1
        WHERE name = ?
        RETURNING value
        """,
        (name,),
    ).fetchone()
    return row[0] - 1


def _get_counter(connection, name: str) -> int:
    row = execute_sql(
        connection,
        "SELECT value FROM counters WHERE name = ?",
        (name,),
    ).fetchone()
    return row["value"] if row is not None else 1


# Public aliases used by app.cards.repository. The private names stay for
# existing internal callers.
allocate_counter = _allocate_counter
bump_counter = _bump_counter
get_counter = _get_counter


def _repository():
    """Import the cards repository lazily to avoid a circular import."""

    from app.cards import repository

    return repository


def _postgres_object_exists(connection, name: str) -> bool:
    """Return True when the connection resolves an unqualified table name.

    ``to_regclass`` walks the active ``search_path`` exactly like the
    application's unqualified queries do, and it returns NULL for a missing
    table instead of raising and aborting the read transaction. The probe is
    read-only.
    """

    row = execute_sql(
        connection,
        "SELECT to_regclass(?) IS NOT NULL",
        (name,),
    ).fetchone()
    return row is not None and bool(row[0])


def _read_postgres_schema_state(connection):
    """Probe table visibility and Alembic revisions without writing anything.

    Returns ``(missing_tables, revisions)``. Both probes stay inside one
    read-only transaction so concurrent DDL cannot split the view the
    application is about to depend on.
    """

    with connection:
        missing = tuple(
            table
            for table in POSTGRES_REQUIRED_TABLES
            if not _postgres_object_exists(connection, table)
        )
        revisions: tuple[str, ...] = ()

        if _postgres_object_exists(connection, ALEMBIC_VERSION_TABLE):
            rows = execute_sql(
                connection,
                "SELECT version_num FROM alembic_version "
                "ORDER BY version_num",
            ).fetchall()
            revisions = tuple(str(row[0]) for row in rows)

    return missing, revisions


def _check_postgres_schema_state(missing, revisions) -> None:
    """Turn observed preflight state into an actionable error, or pass.

    Messages name tables and revision markers only. They never include the
    connection URL, credentials or driver error text.
    """

    if missing:
        raise PostgresPreflightError(
            "PostgreSQL startup preflight failed: the configured database "
            "is missing required tables: " + ", ".join(missing) + ". Online "
            "PostgreSQL Alembic migrations are disabled in this build, so "
            "create or repair the schema with the reviewed offline workflow: "
            "generate the baseline DDL with 'alembic -x "
            "db_url=postgresql+psycopg://user@host/database upgrade head "
            "--sql', apply it to the configured database with psql, and see "
            "docs/sqlite-to-postgres-data-migration.md; or point DATABASE_URL "
            "at the Cards database. The URL is not echoed."
        )

    if not revisions:
        raise PostgresPreflightError(
            "PostgreSQL startup preflight failed: alembic_version is "
            "missing or empty, so the database was not prepared by Alembic. "
            "Online PostgreSQL migrations are disabled in this build: "
            "prepare the schema by generating the baseline with 'alembic -x "
            "db_url=postgresql+psycopg://user@host/database upgrade head "
            "--sql', reviewing it, applying it with psql (see "
            "docs/sqlite-to-postgres-data-migration.md), or point DATABASE_URL "
            "at the Cards database."
        )

    if revisions != (POSTGRES_BASELINE_REVISION,):
        found = ", ".join(revisions)
        raise PostgresPreflightError(
            "PostgreSQL startup preflight failed: alembic_version contains "
            f"{found!r}; expected exactly {POSTGRES_BASELINE_REVISION!r}. "
            "Bring the database to this application's Alembic revision with "
            "the reviewed offline SQL workflow (online PostgreSQL migrations "
            "are disabled in this build; see "
            "docs/sqlite-to-postgres-data-migration.md) before starting it."
        )


def preflight_postgres() -> None:
    """Verify the configured PostgreSQL database without modifying it.

    SQLite selections return immediately so SQLite initialization is
    unchanged. For PostgreSQL this opens one connection, probes the baseline
    tables and the Alembic revision marker, and closes the connection. It
    never creates, alters or drops anything. Driver and connection failures
    keep their existing ``DatabaseConfigurationError`` behaviour; schema
    mismatches raise ``PostgresPreflightError``. No message echoes the URL or
    credentials, and the pytest opt-in guard is enforced before connecting.
    """

    config = get_database_config()

    if config.backend != POSTGRESQL_BACKEND:
        return

    _ensure_postgres_allowed()
    connection = _open_postgres_connection(config.url)

    try:
        missing, revisions = _read_postgres_schema_state(connection)
    except DatabaseConfigurationError:
        raise
    except Exception as error:
        # Only the exception type is reported: driver messages can contain
        # deployment details such as host, role or database names.
        raise PostgresPreflightError(
            "PostgreSQL startup preflight failed: the configured database "
            f"could not be inspected ({type(error).__name__}). Verify the "
            "server is reachable and the configured role may read "
            "alembic_version and the application tables; the URL is not "
            "echoed."
        ) from error
    finally:
        connection.close()

    _check_postgres_schema_state(missing, revisions)


def initialize_database():
    """Create SQLite tables if they do not exist.

    PostgreSQL schema management stays an explicit Alembic operation, so this
    function never creates PostgreSQL tables or seeds counters. When
    PostgreSQL is selected it runs the read-only startup preflight instead,
    which fails fast when the database is unavailable or not the expected
    baseline schema.
    """

    if get_database_config().backend == POSTGRESQL_BACKEND:
        preflight_postgres()
        return

    connection = get_connection()

    try:
        with connection:
            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS cards (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'spec',
                    assignee TEXT,
                    assignee_id INTEGER REFERENCES users(id)
                )
            """)

            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS comments (
                    id INTEGER PRIMARY KEY,
                    card_id INTEGER NOT NULL,
                    author TEXT NOT NULL,
                    text TEXT NOT NULL,
                    FOREIGN KEY (card_id) REFERENCES cards(id)
                )
            """)

            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS counters (
                    name TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
                )
            """)

            # Authentication tables. These are additive only and never
            # touch existing cards, comments, or counters.
            #
            # Batch A (agent role foundation): the CHECK accepts the
            # operator-managed 'agent' role alongside the human roles.
            # Agent card-transition restrictions are Batch D; no real
            # agent accounts may be provisioned until then. Databases
            # created before this change keep the old two-role CHECK
            # until an operator runs the Alembic 0002_agent_role
            # revision; startup never migrates automatically.
            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                        CHECK (role IN ('admin', 'member', 'agent')),
                    created_at TEXT NOT NULL
                )
            """)

            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                )
            """)

            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS login_attempts (
                    attempt_key TEXT PRIMARY KEY,
                    failed_count INTEGER NOT NULL,
                    window_started_at TEXT NOT NULL,
                    locked_until TEXT
                )
            """)

            # AI quotas are scoped to the authenticated user and route.
            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS ai_usage (
                    user_id INTEGER NOT NULL,
                    route TEXT NOT NULL,
                    window_started_at INTEGER NOT NULL,
                    request_count INTEGER NOT NULL,
                    PRIMARY KEY (user_id, route)
                )
            """)

            # C1d-1b: additive Agent Run claim persistence and sanitized audit
            # rows. No prompt, command, output, credential, or secret columns
            # exist. These tables are non-executable state only; no worker or
            # runner reads them to start work.
            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS agent_runs (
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
                )
            """)

            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS agent_run_events (
                    id INTEGER PRIMARY KEY,
                    run_id INTEGER REFERENCES agent_runs(id),
                    card_id INTEGER NOT NULL,
                    agent_id INTEGER NOT NULL,
                    actor_id INTEGER,
                    event TEXT NOT NULL
                        CHECK (event IN ('agent_run.claim.accepted', 'agent_run.claim.replayed', 'agent_run.claim.conflict', 'agent_run.claim.rejected', 'agent_run.claim.recovered')),
                    outcome TEXT NOT NULL
                        CHECK (outcome IN ('success', 'failure')),
                    reason TEXT,
                    created_at INTEGER NOT NULL
                )
            """)

            execute_sql(connection, """
                CREATE UNIQUE INDEX IF NOT EXISTS ux_agent_runs_one_active_card
                ON agent_runs(card_id)
                WHERE claim_state = 'claimed'
            """)

            # C5b: additive lifecycle persistence and append-only sanitized
            # transition audit rows. No prompt, command, card text, output,
            # credential, or secret columns exist. These tables are
            # non-executable state only; no worker, dispatcher, or runner
            # reads them to start work.
            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS agent_run_lifecycle (
                    run_id INTEGER NOT NULL,
                    card_id INTEGER NOT NULL,
                    agent_id INTEGER NOT NULL,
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
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (run_id),
                    CHECK (length(worker_id) BETWEEN 1 AND 128),
                    CHECK (fencing_token > 0),
                    CHECK (state IN ('claimed', 'preparing', 'prepared', 'running', 'testing', 'delivery_pending', 'delivered', 'failed', 'cancelled', 'timed_out')),
                    CHECK (transition_seq >= 0),
                    CHECK (last_transition_id IS NULL OR length(last_transition_id) BETWEEN 1 AND 128),
                    CHECK (last_reason IS NULL OR length(last_reason) BETWEEN 1 AND 128),
                    CHECK (requires_reconciliation IN (0, 1)),
                    CHECK (recovery_required_at IS NULL OR recovery_required_at >= 0),
                    CHECK (recovered_at IS NULL OR recovered_at >= 0),
                    CHECK (recovered_at IS NULL OR recovery_required_at IS NOT NULL),
                    CHECK (created_at >= 0),
                    CHECK (updated_at >= 0),
                    FOREIGN KEY (run_id) REFERENCES agent_runs(id),
                    FOREIGN KEY (card_id) REFERENCES cards(id),
                    FOREIGN KEY (agent_id) REFERENCES users(id)
                )
            """)

            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS agent_run_lifecycle_transitions (
                    run_id INTEGER NOT NULL,
                    transition_seq INTEGER NOT NULL,
                    transition_id TEXT,
                    from_state TEXT,
                    to_state TEXT NOT NULL,
                    reason TEXT,
                    event TEXT NOT NULL,
                    actor_kind TEXT NOT NULL,
                    actor_id INTEGER,
                    worker_id TEXT,
                    requires_reconciliation INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    CHECK (transition_seq >= 0),
                    CHECK (transition_id IS NULL OR length(transition_id) BETWEEN 1 AND 128),
                    CHECK (from_state IS NULL OR from_state IN ('claimed', 'preparing', 'prepared', 'running', 'testing', 'delivery_pending', 'delivered', 'failed', 'cancelled', 'timed_out')),
                    CHECK (to_state IN ('claimed', 'preparing', 'prepared', 'running', 'testing', 'delivery_pending', 'delivered', 'failed', 'cancelled', 'timed_out')),
                    CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 128),
                    CHECK (event IN ('agent_run.lifecycle.created', 'agent_run.lifecycle.transitioned', 'agent_run.lifecycle.recovered', 'agent_run.lifecycle.reconciliation_required')),
                    CHECK (actor_kind IN ('worker', 'human', 'recovery')),
                    CHECK (worker_id IS NULL OR length(worker_id) BETWEEN 1 AND 128),
                    CHECK (requires_reconciliation IN (0, 1)),
                    CHECK (created_at >= 0),
                    PRIMARY KEY (run_id, transition_seq),
                    FOREIGN KEY (run_id) REFERENCES agent_run_lifecycle(run_id),
                    FOREIGN KEY (actor_id) REFERENCES users(id)
                )
            """)

            execute_sql(connection, """
                CREATE UNIQUE INDEX IF NOT EXISTS
                    ux_agent_run_lifecycle_transitions_idempotency
                ON agent_run_lifecycle_transitions(run_id, transition_id)
                WHERE transition_id IS NOT NULL
            """)

            # C6b: additive durable operation-intent persistence and
            # append-only sanitized intent audit rows. No prompt, command,
            # card text, output, credential, or secret columns exist. These
            # tables are non-executable state only; no dispatcher, executor, or
            # runner reads them to start work.
            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS agent_run_operation_intents (
                    operation_id TEXT NOT NULL,
                    run_id INTEGER NOT NULL,
                    operation_type TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    fingerprint_version TEXT NOT NULL DEFAULT 'sha256-v1',
                    request_fingerprint TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL,
                    lifecycle_version INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    external_operation_id TEXT,
                    reconciliation_reason TEXT,
                    reconciliation_metadata TEXT NOT NULL DEFAULT '{}',
                    dispatch_started_at INTEGER,
                    completed_at INTEGER,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (operation_id),
                    CHECK (length(operation_id) BETWEEN 1 AND 128),
                    CHECK (operation_type IN ('prepare_isolation', 'run_tests', 'commit_branch', 'run_agent', 'push_branch', 'create_pull_request', 'cleanup')),
                    CHECK (length(idempotency_key) BETWEEN 1 AND 128),
                    CHECK (fingerprint_version = 'sha256-v1'),
                    CHECK (length(request_fingerprint) = 64),
                    CHECK (length(worker_id) BETWEEN 1 AND 128),
                    CHECK (fencing_token > 0),
                    CHECK (lifecycle_version >= 0),
                    CHECK (state IN ('recorded_not_dispatched', 'side_effect_may_have_started', 'confirmed_succeeded', 'confirmed_failed', 'ambiguous', 'requires_reconciliation')),
                    CHECK (version >= 1),
                    CHECK (external_operation_id IS NULL OR length(external_operation_id) BETWEEN 1 AND 128),
                    CHECK (reconciliation_reason IS NULL OR length(reconciliation_reason) BETWEEN 1 AND 128),
                    CHECK (length(reconciliation_metadata) <= 1024),
                    CHECK (dispatch_started_at IS NULL OR dispatch_started_at >= 0),
                    CHECK (completed_at IS NULL OR completed_at >= 0),
                    CHECK (created_at >= 0),
                    CHECK (updated_at >= 0),
                    CHECK (completed_at IS NULL OR dispatch_started_at IS NOT NULL),
                    CHECK ((state IN ('confirmed_succeeded', 'confirmed_failed') AND completed_at IS NOT NULL) OR (state NOT IN ('confirmed_succeeded', 'confirmed_failed') AND completed_at IS NULL)),
                    CHECK (request_fingerprint NOT GLOB '*[^0-9a-f]*'),
                    CHECK (reconciliation_reason IS NULL OR reconciliation_reason IN ('intent_created', 'dispatch_started', 'provider_ack_success', 'provider_ack_failed', 'response_lost', 'provider_timeout', 'connection_lost', 'worker_interrupted', 'lease_expired', 'reconciliation_required', 'reconciliation_unavailable', 'read_only_evidence', 'human_review_confirmed', 'human_review_rejected', 'cancelled_before_dispatch', 'untrusted_evidence')),
                    FOREIGN KEY (run_id) REFERENCES agent_run_lifecycle(run_id)
                )
            """)

            execute_sql(connection, """
                CREATE UNIQUE INDEX IF NOT EXISTS
                    ux_agent_run_operation_intents_idempotency
                ON agent_run_operation_intents(run_id, idempotency_key)
            """)

            execute_sql(connection, """
                CREATE TABLE IF NOT EXISTS agent_run_operation_intent_events (
                    operation_id TEXT NOT NULL,
                    event_seq INTEGER NOT NULL,
                    event_id TEXT,
                    event TEXT NOT NULL,
                    from_state TEXT,
                    to_state TEXT NOT NULL,
                    reason TEXT,
                    actor_kind TEXT NOT NULL,
                    actor_id INTEGER,
                    worker_id TEXT,
                    fencing_token INTEGER,
                    lifecycle_version INTEGER,
                    version INTEGER NOT NULL,
                    external_operation_id TEXT,
                    metadata TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (operation_id, event_seq),
                    CHECK (event_seq >= 1),
                    CHECK (event_id IS NULL OR length(event_id) BETWEEN 1 AND 128),
                    CHECK (event IN ('agent_operation.intent.created', 'agent_operation.dispatch.started', 'agent_operation.outcome.recorded', 'agent_operation.reconciliation.required', 'agent_operation.reconciled')),
                    CHECK (from_state IS NULL OR from_state IN ('recorded_not_dispatched', 'side_effect_may_have_started', 'confirmed_succeeded', 'confirmed_failed', 'ambiguous', 'requires_reconciliation')),
                    CHECK (to_state IN ('recorded_not_dispatched', 'side_effect_may_have_started', 'confirmed_succeeded', 'confirmed_failed', 'ambiguous', 'requires_reconciliation')),
                    CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 128),
                    CHECK (actor_kind IN ('worker', 'human', 'recovery')),
                    CHECK (worker_id IS NULL OR length(worker_id) BETWEEN 1 AND 128),
                    CHECK (fencing_token IS NULL OR fencing_token > 0),
                    CHECK (lifecycle_version IS NULL OR lifecycle_version >= 0),
                    CHECK (version >= 1),
                    CHECK (external_operation_id IS NULL OR length(external_operation_id) BETWEEN 1 AND 128),
                    CHECK (length(metadata) <= 1024),
                    CHECK (created_at >= 0),
                    CHECK (reason IS NULL OR reason IN ('intent_created', 'dispatch_started', 'provider_ack_success', 'provider_ack_failed', 'response_lost', 'provider_timeout', 'connection_lost', 'worker_interrupted', 'lease_expired', 'reconciliation_required', 'reconciliation_unavailable', 'read_only_evidence', 'human_review_confirmed', 'human_review_rejected', 'cancelled_before_dispatch', 'untrusted_evidence')),
                    FOREIGN KEY (operation_id) REFERENCES agent_run_operation_intents(operation_id),
                    FOREIGN KEY (actor_id) REFERENCES users(id)
                )
            """)

            execute_sql(connection, """
                CREATE UNIQUE INDEX IF NOT EXISTS
                    ux_agent_run_operation_intent_events_event_id
                ON agent_run_operation_intent_events(operation_id, event_id)
                WHERE event_id IS NOT NULL
            """)

            # Existing databases created before the counters table must
            # continue IDs from their highest stored IDs.
            _seed_counter(connection, CARD_COUNTER, "cards")
            _seed_counter(connection, COMMENT_COUNTER, "comments")
            _seed_counter(connection, AGENT_RUN_COUNTER, "agent_runs")
            _seed_counter(
                connection,
                AGENT_RUN_EVENT_COUNTER,
                "agent_run_events",
            )
            fencing_row = execute_sql(
                connection,
                "SELECT COALESCE(MAX(fencing_token), 0) FROM agent_runs",
            ).fetchone()
            fencing_maximum = (
                int(fencing_row[0])
                if fencing_row is not None and fencing_row[0] is not None
                else 0
            )
            _bump_counter(
                connection,
                AGENT_RUN_FENCING_COUNTER,
                fencing_maximum + 1,
            )
    finally:
        connection.close()


def create_card(card: dict):
    """Backward-compatible wrapper for the cards repository."""

    return _repository().create_card(card)


def save_card(card: dict):
    """Backward-compatible wrapper for the cards repository."""

    return _repository().save_card(card)


def update_card(card_id: int, transform):
    """Backward-compatible wrapper for the cards repository."""

    return _repository().update_card(card_id, transform)


def load_cards():
    """Backward-compatible wrapper for the cards repository."""

    return _repository().load_cards()


def get_card(card_id: int):
    """Backward-compatible wrapper for the cards repository."""

    return _repository().get_card(card_id)


def create_comment(comment: dict):
    """Backward-compatible wrapper for the cards repository."""

    return _repository().create_comment(comment)


def load_comments():
    """Backward-compatible wrapper for the cards repository."""

    return _repository().load_comments()


def list_comments(card_id: int):
    """Backward-compatible wrapper for the cards repository."""

    return _repository().list_comments(card_id)


def delete_card(card_id: int) -> bool:
    """Backward-compatible wrapper for the cards repository."""

    return _repository().delete_card(card_id)


def get_next_ids():
    """Backward-compatible wrapper for the cards repository."""

    return _repository().get_next_ids()


def _is_unique_violation(error: Exception) -> bool:
    """Return True for a SQLite or DB-API unique-constraint failure."""

    if isinstance(error, sqlite3.IntegrityError):
        return "unique" in str(error).casefold()

    if getattr(error, "sqlstate", None) == "23505":
        return True

    if getattr(error, "pgcode", None) == "23505":
        return True

    return getattr(getattr(error, "diag", None), "sqlstate", None) == "23505"


def create_user(
    username: str,
    password_hash: str,
    role: str,
    created_at: str,
) -> int:
    """Insert an authentication user and return its ID."""

    connection = get_connection()
    backend = backend_for(connection)

    sql = """
        INSERT INTO users (
            username, password_hash, role, created_at
        )
        VALUES (?, ?, ?, ?)
    """

    if backend == POSTGRESQL_BACKEND:
        # psycopg has no cursor.lastrowid; ask PostgreSQL to return the value.
        sql += " RETURNING id"

    user_id = None

    try:
        try:
            with connection:
                cursor = execute_sql(
                    connection,
                    sql,
                    (username, password_hash, role, created_at),
                )

                if backend == POSTGRESQL_BACKEND:
                    user_id = cursor.fetchone()[0]
                else:
                    user_id = cursor.lastrowid
        except Exception as error:
            if _is_unique_violation(error):
                raise UserAlreadyExistsError(
                    "A user with this username already exists."
                ) from error

            raise
    finally:
        connection.close()

    return user_id


def get_user_by_username(username: str):
    """Return a user row by username, or None."""

    connection = get_connection()

    try:
        row = execute_sql(
            connection,
            "SELECT * FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    finally:
        connection.close()

    return dict(row) if row is not None else None


def get_user_by_id(user_id: int):
    """Return a user row by ID, or None."""

    connection = get_connection()

    try:
        row = execute_sql(
            connection,
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    finally:
        connection.close()

    return dict(row) if row is not None else None


def count_users() -> int:
    """Return the number of authentication users."""

    connection = get_connection()

    try:
        return execute_sql(
            connection,
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]
    finally:
        connection.close()


def update_user_password_hash(user_id: int, password_hash: str) -> bool:
    """Replace a user's stored password hash. Returns True when updated."""

    connection = get_connection()

    try:
        with connection:
            cursor = execute_sql(
                connection,
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (password_hash, user_id),
            )
    finally:
        connection.close()

    return cursor.rowcount > 0


def create_session(
    token_hash: str,
    user_id: int,
    expires_at: str,
):
    """Persist a hashed bearer token with its expiry."""

    connection = get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                """
                INSERT INTO sessions (token_hash, user_id, expires_at)
                VALUES (?, ?, ?)
                """,
                (token_hash, user_id, expires_at),
            )
    finally:
        connection.close()


def get_session(token_hash: str):
    """Return a session joined with its user, or None."""

    connection = get_connection()

    try:
        row = execute_sql(
            connection,
            """
            SELECT
                sessions.token_hash,
                sessions.user_id,
                sessions.expires_at,
                users.username,
                users.role
            FROM sessions
            JOIN users ON users.id = sessions.user_id
            WHERE sessions.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
    finally:
        connection.close()

    return dict(row) if row is not None else None


def delete_session(token_hash: str):
    """Delete a single session by token hash."""

    connection = get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                "DELETE FROM sessions WHERE token_hash = ?",
                (token_hash,),
            )
    finally:
        connection.close()


def delete_expired_sessions(now_iso: str):
    """Delete sessions whose expiry is at or before the given time."""

    connection = get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                "DELETE FROM sessions WHERE expires_at <= ?",
                (now_iso,),
            )
    finally:
        connection.close()


def get_login_attempt(attempt_key: str):
    """Return the rate-limit record for a key, or None."""

    connection = get_connection()

    try:
        row = execute_sql(
            connection,
            """
            SELECT
                attempt_key,
                failed_count,
                window_started_at,
                locked_until
            FROM login_attempts
            WHERE attempt_key = ?
            """,
            (attempt_key,),
        ).fetchone()
    finally:
        connection.close()

    return dict(row) if row is not None else None


def record_login_failure(
    attempt_key: str,
    now_iso: str,
    window_start_iso: str,
    max_attempts: int,
    locked_until_iso: str,
    max_rows: int | None = None,
):
    """Atomically count a failed login and lock the key when needed.

    ``window_start_iso`` is the oldest timestamp still inside the counting
    window, so an older record is reset instead of being counted forever.
    """

    if max_rows is None:
        max_rows = LOGIN_ATTEMPT_MAX_ROWS

    connection = get_connection()

    try:
        with connection:
            # One UPSERT keeps concurrent failures from losing increments.
            execute_sql(
                connection,
                """
                INSERT INTO login_attempts (
                    attempt_key, failed_count, window_started_at, locked_until
                )
                VALUES (?, 1, ?, NULL)
                ON CONFLICT(attempt_key) DO UPDATE SET
                    failed_count = CASE
                        WHEN login_attempts.window_started_at <= ?
                        THEN 1
                        ELSE login_attempts.failed_count + 1
                    END,
                    window_started_at = CASE
                        WHEN login_attempts.window_started_at <= ?
                        THEN excluded.window_started_at
                        ELSE login_attempts.window_started_at
                    END,
                    locked_until = CASE
                        WHEN login_attempts.window_started_at <= ?
                        THEN NULL
                        WHEN login_attempts.failed_count + 1 >= ?
                        THEN ?
                        ELSE login_attempts.locked_until
                    END
                """,
                (
                    attempt_key,
                    now_iso,
                    window_start_iso,
                    window_start_iso,
                    window_start_iso,
                    max_attempts,
                    locked_until_iso,
                ),
            )

            # Drop expired records and cap the table under spray attacks.
            execute_sql(
                connection,
                """
                DELETE FROM login_attempts
                WHERE window_started_at <= ?
                  AND (locked_until IS NULL OR locked_until <= ?)
                """,
                (window_start_iso, now_iso),
            )

            total = execute_sql(
                connection,
                "SELECT COUNT(*) FROM login_attempts"
            ).fetchone()[0]

            if total > max_rows:
                execute_sql(
                    connection,
                    """
                    DELETE FROM login_attempts
                    WHERE attempt_key IN (
                        SELECT attempt_key
                        FROM login_attempts
                        ORDER BY window_started_at, attempt_key
                        LIMIT ?
                    )
                    """,
                    (total - max_rows,),
                )
    finally:
        connection.close()


def clear_login_failures(attempt_key: str):
    """Remove the rate-limit record after a successful login."""

    connection = get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                "DELETE FROM login_attempts WHERE attempt_key = ?",
                (attempt_key,),
            )
    finally:
        connection.close()


def consume_ai_quotas(
    user_id: int,
    quotas: list[tuple[str, int, int]],
    now: datetime,
) -> int | None:
    """Atomically consume every supplied quota or none of them.

    ``quotas`` contains ``(route, limit, window_seconds)`` tuples. All
    routes are checked and incremented in one transaction so an OCR
    request cannot charge only one of its two quotas. Returns the number
    of seconds to wait when any quota is exhausted, otherwise ``None``.
    """

    now_epoch = int(now.timestamp())
    longest_window = max(window for _, _, window in quotas)

    connection = get_connection()
    backend = backend_for(connection)

    try:
        if backend == POSTGRESQL_BACKEND:
            # Serialise the read/check/write sequence for this user. A
            # transaction-scoped advisory lock is released automatically by
            # COMMIT or ROLLBACK, so a rejected request cannot leave the user
            # blocked. PostgreSQL starts the transaction on this statement.
            execute_sql(
                connection,
                "SELECT pg_advisory_xact_lock(?)",
                (user_id,),
            )
        else:
            # Serialize the read/check/write sequence across SQLite
            # processes.
            execute_sql(connection, "BEGIN IMMEDIATE")

        # Expire stale windows and cap the table under abuse.
        execute_sql(
            connection,
            "DELETE FROM ai_usage WHERE window_started_at <= ?",
            (now_epoch - longest_window,),
        )

        total = execute_sql(
            connection,
            "SELECT COUNT(*) FROM ai_usage"
        ).fetchone()[0]

        if total > AI_USAGE_MAX_ROWS:
            if backend == POSTGRESQL_BACKEND:
                # rowid is SQLite-only. Prune by the composite primary key.
                execute_sql(
                    connection,
                    """
                    DELETE FROM ai_usage
                    WHERE (user_id, route) IN (
                        SELECT user_id, route
                        FROM ai_usage
                        ORDER BY window_started_at, user_id, route
                        LIMIT ?
                    )
                    """,
                    (total - AI_USAGE_MAX_ROWS,),
                )
            else:
                execute_sql(
                    connection,
                    """
                    DELETE FROM ai_usage
                    WHERE rowid IN (
                        SELECT rowid
                        FROM ai_usage
                        ORDER BY window_started_at, user_id, route
                        LIMIT ?
                    )
                    """,
                    (total - AI_USAGE_MAX_ROWS,),
                )

        decisions = []
        retry_after = 0

        for route, limit, window_seconds in quotas:
            row = execute_sql(
                connection,
                """
                SELECT window_started_at, request_count
                FROM ai_usage
                WHERE user_id = ? AND route = ?
                """,
                (user_id, route),
            ).fetchone()

            if (
                row is not None
                and now_epoch - row["window_started_at"] < window_seconds
            ):
                started_at = row["window_started_at"]
                current_count = row["request_count"]
            else:
                started_at = now_epoch
                current_count = 0

            if current_count >= limit:
                retry_after = max(
                    retry_after,
                    started_at + window_seconds - now_epoch,
                )

            decisions.append((route, started_at, current_count))

        if retry_after > 0:
            # A rejected request must not consume any quota.
            connection.rollback()
            return max(1, retry_after)

        for route, started_at, current_count in decisions:
            execute_sql(
                connection,
                """
                INSERT INTO ai_usage (
                    user_id, route, window_started_at, request_count
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, route) DO UPDATE SET
                    window_started_at = excluded.window_started_at,
                    request_count = excluded.request_count
                """,
                (user_id, route, started_at, current_count + 1),
            )

        connection.commit()
        return None
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    initialize_database()

    if get_database_config().backend == POSTGRESQL_BACKEND:
        print(
            "PostgreSQL startup preflight passed; the schema is managed by "
            "Alembic and nothing was created."
        )
    else:
        print("SQLite database initialized successfully!")
