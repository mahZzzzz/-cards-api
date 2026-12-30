"""Table specifications and read-only SQLite snapshot loading.

This module knows the legacy SQLite schema and the matching Alembic baseline.
It only ever opens the source database with SQLite's ``mode=ro`` URI and
``PRAGMA query_only``; no function here writes either database.

All validation messages identify a table, column and row ordinal. They never
include stored values, so password hashes and session token hashes cannot leak
through logs.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app.models import CardStatus

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROJECT_DATABASE = (PROJECT_ROOT / "cards.db").resolve()

# Must match the single Alembic head. tests/test_data_migration.py pins this
# constant to migrations/versions so a future revision cannot drift silently.
# Batch A (0002_agent_role) widened users.role to accept 'agent'; Batch B
# (0003_assignee_identity) added cards.assignee_id with a users FK; C1d-1b
# (0004_agent_runs) added the additive Agent Run claim and sanitized audit
# tables; C5b (0005_agent_lifecycle_persistence) added the additive lifecycle
# state and transition audit tables; C6b (0006_agent_operation_intent) added
# the additive operation-intent and sanitized intent audit tables; C7b
# (0007_agent_operation_intent_hardening) closed the reason and fingerprint
# CHECK constraints. A data-migration target must therefore be prepared with
# the reviewed offline SQL through head so its schema matches the source spec.
EXPECTED_ALEMBIC_REVISION = "0007_agent_operation_intent_hardening"

CARD_COUNTER = "next_card_id"
COMMENT_COUNTER = "next_comment_id"

USER_ROLES = frozenset({"admin", "member", "agent"})
CARD_STATUSES = frozenset(status.value for status in CardStatus)

# Tables that may exist in a SQLite file without holding application data.
IGNORED_SQLITE_TABLES = frozenset({"alembic_version"})

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


class MigrationError(RuntimeError):
    """Base class for an aborted migration."""


class UnsafeSourceError(MigrationError):
    """The requested source path is not safe to read."""


class SourceValidationError(MigrationError):
    """The source database is unreadable or does not match the expected schema."""


class DataValidationError(MigrationError):
    """A row contains a value that cannot be copied safely."""


class TargetConfigurationError(MigrationError):
    """The target URL or driver is invalid or unavailable."""


class TargetValidationError(MigrationError):
    """The target is not an Alembic-prepared, empty Cards database."""


class TargetNotEmptyError(TargetValidationError):
    """The target already contains application rows."""


class TargetWriteError(MigrationError):
    """A write against the target failed."""


class MigrationVerificationError(MigrationError):
    """Post-insert verification found a mismatch."""


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    kind: str  # "text", "integer" (32-bit) or "bigint" (64-bit)
    nullable: bool = False


@dataclass(frozen=True)
class Reference:
    column: str
    parent_table: str
    parent_column: str


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[ColumnSpec, ...]
    key_columns: tuple[str, ...]
    references: tuple[Reference, ...] = ()

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)

    @property
    def key_indexes(self) -> tuple[int, ...]:
        return tuple(self.column_names.index(name) for name in self.key_columns)

    def index_of(self, column: str) -> int:
        return self.column_names.index(column)


# Insert order respects foreign keys: users before sessions and ai_usage,
# cards before comments, cards/users before agent_runs, agent_runs before
# agent_run_events and agent_run_lifecycle, agent_run_lifecycle before
# agent_run_lifecycle_transitions and agent_run_operation_intents, and
# agent_run_operation_intents before agent_run_operation_intent_events.
# counters and login_attempts have no dependencies.
TABLES: tuple[TableSpec, ...] = (
    TableSpec(
        "users",
        (
            ColumnSpec("id", "bigint"),
            ColumnSpec("username", "text"),
            ColumnSpec("password_hash", "text"),
            ColumnSpec("role", "text"),
            ColumnSpec("created_at", "text"),
        ),
        ("id",),
    ),
    TableSpec(
        "sessions",
        (
            ColumnSpec("token_hash", "text"),
            ColumnSpec("user_id", "bigint"),
            ColumnSpec("expires_at", "text"),
        ),
        ("token_hash",),
        (Reference("user_id", "users", "id"),),
    ),
    TableSpec(
        "cards",
        (
            ColumnSpec("id", "bigint"),
            ColumnSpec("title", "text"),
            ColumnSpec("description", "text"),
            ColumnSpec("status", "text"),
            ColumnSpec("assignee", "text", nullable=True),
            ColumnSpec("assignee_id", "bigint", nullable=True),
        ),
        ("id",),
        # Batch B: the identity-linked assignment. Nullable, so a card may
        # reference users.id or carry no reference at all; the engine's
        # orphan check ignores nulls.
        (Reference("assignee_id", "users", "id"),),
    ),
    TableSpec(
        "comments",
        (
            ColumnSpec("id", "bigint"),
            ColumnSpec("card_id", "bigint"),
            ColumnSpec("author", "text"),
            ColumnSpec("text", "text"),
        ),
        ("id",),
        (Reference("card_id", "cards", "id"),),
    ),
    TableSpec(
        "agent_runs",
        (
            ColumnSpec("id", "bigint"),
            ColumnSpec("card_id", "bigint"),
            ColumnSpec("agent_id", "bigint"),
            ColumnSpec("requested_by", "bigint"),
            ColumnSpec("idempotency_key", "text"),
            ColumnSpec("claim_state", "text"),
            ColumnSpec("fencing_token", "bigint"),
            ColumnSpec("lease_expires_at", "bigint"),
            ColumnSpec("heartbeat_at", "bigint"),
            ColumnSpec("created_at", "bigint"),
            ColumnSpec("updated_at", "bigint"),
        ),
        ("id",),
        (
            Reference("card_id", "cards", "id"),
            Reference("agent_id", "users", "id"),
            Reference("requested_by", "users", "id"),
        ),
    ),
    TableSpec(
        "agent_run_events",
        (
            ColumnSpec("id", "bigint"),
            ColumnSpec("run_id", "bigint", nullable=True),
            ColumnSpec("card_id", "bigint"),
            ColumnSpec("agent_id", "bigint"),
            ColumnSpec("actor_id", "bigint", nullable=True),
            ColumnSpec("event", "text"),
            ColumnSpec("outcome", "text"),
            ColumnSpec("reason", "text", nullable=True),
            ColumnSpec("created_at", "bigint"),
        ),
        ("id",),
        (Reference("run_id", "agent_runs", "id"),),
    ),
    TableSpec(
        "agent_run_lifecycle",
        (
            ColumnSpec("run_id", "bigint"),
            ColumnSpec("card_id", "bigint"),
            ColumnSpec("agent_id", "bigint"),
            ColumnSpec("worker_id", "text"),
            ColumnSpec("fencing_token", "bigint"),
            ColumnSpec("state", "text"),
            ColumnSpec("transition_seq", "bigint"),
            ColumnSpec("last_transition_id", "text", nullable=True),
            ColumnSpec("last_reason", "text", nullable=True),
            ColumnSpec("requires_reconciliation", "integer"),
            ColumnSpec("recovery_required_at", "bigint", nullable=True),
            ColumnSpec("recovered_at", "bigint", nullable=True),
            ColumnSpec("created_at", "bigint"),
            ColumnSpec("updated_at", "bigint"),
        ),
        ("run_id",),
        (
            Reference("run_id", "agent_runs", "id"),
            Reference("card_id", "cards", "id"),
            Reference("agent_id", "users", "id"),
        ),
    ),
    TableSpec(
        "agent_run_lifecycle_transitions",
        (
            ColumnSpec("run_id", "bigint"),
            ColumnSpec("transition_seq", "bigint"),
            ColumnSpec("transition_id", "text", nullable=True),
            ColumnSpec("from_state", "text", nullable=True),
            ColumnSpec("to_state", "text"),
            ColumnSpec("reason", "text", nullable=True),
            ColumnSpec("event", "text"),
            ColumnSpec("actor_kind", "text"),
            ColumnSpec("actor_id", "bigint", nullable=True),
            ColumnSpec("worker_id", "text", nullable=True),
            ColumnSpec("requires_reconciliation", "integer"),
            ColumnSpec("created_at", "bigint"),
        ),
        ("run_id", "transition_seq"),
        (
            Reference("run_id", "agent_run_lifecycle", "run_id"),
            Reference("actor_id", "users", "id"),
        ),
    ),
    TableSpec(
        "agent_run_operation_intents",
        (
            ColumnSpec("operation_id", "text"),
            ColumnSpec("run_id", "bigint"),
            ColumnSpec("operation_type", "text"),
            ColumnSpec("idempotency_key", "text"),
            ColumnSpec("fingerprint_version", "text"),
            ColumnSpec("request_fingerprint", "text"),
            ColumnSpec("worker_id", "text"),
            ColumnSpec("fencing_token", "bigint"),
            ColumnSpec("lifecycle_version", "bigint"),
            ColumnSpec("state", "text"),
            ColumnSpec("version", "bigint"),
            ColumnSpec("external_operation_id", "text", nullable=True),
            ColumnSpec("reconciliation_reason", "text", nullable=True),
            ColumnSpec("reconciliation_metadata", "text"),
            ColumnSpec("dispatch_started_at", "bigint", nullable=True),
            ColumnSpec("completed_at", "bigint", nullable=True),
            ColumnSpec("created_at", "bigint"),
            ColumnSpec("updated_at", "bigint"),
        ),
        ("operation_id",),
        (Reference("run_id", "agent_run_lifecycle", "run_id"),),
    ),
    TableSpec(
        "agent_run_operation_intent_events",
        (
            ColumnSpec("operation_id", "text"),
            ColumnSpec("event_seq", "bigint"),
            ColumnSpec("event_id", "text", nullable=True),
            ColumnSpec("event", "text"),
            ColumnSpec("from_state", "text", nullable=True),
            ColumnSpec("to_state", "text"),
            ColumnSpec("reason", "text", nullable=True),
            ColumnSpec("actor_kind", "text"),
            ColumnSpec("actor_id", "bigint", nullable=True),
            ColumnSpec("worker_id", "text", nullable=True),
            ColumnSpec("fencing_token", "bigint", nullable=True),
            ColumnSpec("lifecycle_version", "bigint", nullable=True),
            ColumnSpec("version", "bigint"),
            ColumnSpec("external_operation_id", "text", nullable=True),
            ColumnSpec("metadata", "text"),
            ColumnSpec("created_at", "bigint"),
        ),
        ("operation_id", "event_seq"),
        (
            Reference(
                "operation_id",
                "agent_run_operation_intents",
                "operation_id",
            ),
            Reference("actor_id", "users", "id"),
        ),
    ),
    TableSpec(
        "counters",
        (
            ColumnSpec("name", "text"),
            ColumnSpec("value", "bigint"),
        ),
        ("name",),
    ),
    TableSpec(
        "login_attempts",
        (
            ColumnSpec("attempt_key", "text"),
            ColumnSpec("failed_count", "integer"),
            ColumnSpec("window_started_at", "text"),
            ColumnSpec("locked_until", "text", nullable=True),
        ),
        ("attempt_key",),
    ),
    TableSpec(
        "ai_usage",
        (
            ColumnSpec("user_id", "bigint"),
            ColumnSpec("route", "text"),
            ColumnSpec("window_started_at", "bigint"),
            ColumnSpec("request_count", "integer"),
        ),
        ("user_id", "route"),
        # ai_usage has no declared foreign key in the baseline schema, but the
        # application scopes quotas to an existing authenticated user.
        (Reference("user_id", "users", "id"),),
    ),
)

TABLES_BY_NAME = {spec.name: spec for spec in TABLES}

# Serial-backed columns created by the Alembic baseline. cards.id and
# comments.id are normally supplied from the counters table, but their
# sequences are advanced as well so an accidental default insert cannot
# immediately collide with an existing row.
SERIAL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("cards", "id"),
    ("comments", "id"),
    ("users", "id"),
)


@dataclass(frozen=True)
class SourceSnapshot:
    """A validated, in-memory snapshot of all migrated SQLite rows."""

    path: Path
    rows: dict[str, tuple[tuple, ...]]
    row_counts: dict[str, int]
    fingerprints: dict[str, str]
    primary_keys: dict[str, frozenset[tuple]]
    counters: dict[str, int]


class RowFingerprint:
    """Deterministic content fingerprint for a table's rows."""

    def __init__(self, columns: Sequence[str]):
        self._digest = hashlib.sha256()
        self._digest.update(("|".join(columns) + "\n").encode("utf-8"))

    def update(self, row: Sequence) -> None:
        payload = json.dumps(
            list(row),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self._digest.update(len(payload).to_bytes(8, "big"))
        self._digest.update(payload)

    @property
    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def _range_for(kind: str) -> tuple[int, int]:
    if kind == "integer":
        return _INT32_MIN, _INT32_MAX

    if kind == "bigint":
        return _INT64_MIN, _INT64_MAX

    raise AssertionError(f"Unknown integer kind: {kind!r}")


def validate_row(spec: TableSpec, row: Sequence, ordinal: int) -> None:
    """Validate one row without echoing any stored value."""

    if len(row) != len(spec.columns):
        raise DataValidationError(
            f"{spec.name} row {ordinal} has {len(row)} values; "
            f"expected {len(spec.columns)}."
        )

    for column, value in zip(spec.columns, row):
        if value is None:
            if not column.nullable:
                raise DataValidationError(
                    f"{spec.name} row {ordinal}: column {column.name!r} "
                    "must not be null."
                )
            continue

        if column.kind == "text":
            if not isinstance(value, str):
                raise DataValidationError(
                    f"{spec.name} row {ordinal}: column {column.name!r} "
                    "must be text."
                )
            continue

        if type(value) is not int:
            raise DataValidationError(
                f"{spec.name} row {ordinal}: column {column.name!r} "
                "must be an integer."
            )

        minimum, maximum = _range_for(column.kind)

        if not minimum <= value <= maximum:
            raise DataValidationError(
                f"{spec.name} row {ordinal}: column {column.name!r} is "
                f"outside the {column.kind} range."
            )

    if spec.name == "users":
        role = row[spec.index_of("role")]

        if role not in USER_ROLES:
            raise DataValidationError(
                f"users row {ordinal}: role must be 'admin', 'member' "
                "or 'agent'."
            )

    if spec.name == "cards":
        status = row[spec.index_of("status")]

        if status not in CARD_STATUSES:
            raise DataValidationError(
                f"cards row {ordinal}: status is not a supported card status."
            )


def planned_sequence_next_values(
    snapshot: SourceSnapshot,
) -> dict[tuple[str, str], int]:
    """Return the next value each PostgreSQL serial sequence should produce.

    ``cards`` and ``comments`` reuse the persisted counters, which are the next
    IDs the application will allocate. ``users`` has no counter, so it uses the
    highest stored ID plus one.
    """

    values: dict[tuple[str, str], int] = {}

    for table, column in SERIAL_COLUMNS:
        spec = TABLES_BY_NAME[table]
        index = spec.index_of(column)
        maximum = max(
            (row[index] for row in snapshot.rows[table]),
            default=0,
        )

        if table == "cards":
            next_value = snapshot.counters[CARD_COUNTER]
        elif table == "comments":
            next_value = snapshot.counters[COMMENT_COUNTER]
        else:
            next_value = maximum + 1

        values[(table, column)] = max(next_value, maximum + 1)

    return values


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return left == right


def _resolve_source(path: str | os.PathLike) -> Path:
    raw = Path(path).expanduser()

    try:
        resolved = raw.resolve()
    except OSError:
        resolved = raw.absolute()

    if _same_file(resolved, PROJECT_DATABASE):
        raise UnsafeSourceError(
            "Refusing to read the project's real cards.db. Point --source at "
            "a verified backup or a temporary copy instead."
        )

    if not resolved.exists():
        raise SourceValidationError(
            f"Source SQLite database does not exist: {resolved}"
        )

    if not resolved.is_file():
        raise SourceValidationError(
            f"Source path is not a file: {resolved}"
        )

    return resolved


def _connect_read_only(path: Path) -> sqlite3.Connection:
    uri = f"{path.as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _table_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {row["name"] for row in rows}


def _check_tables(names: set[str], source: Path) -> None:
    expected = set(TABLES_BY_NAME)
    ignored = {
        name
        for name in names
        if name in IGNORED_SQLITE_TABLES or name.startswith("sqlite_")
    }
    unexpected = sorted(names - expected - ignored)

    if unexpected:
        raise SourceValidationError(
            f"Source {source} contains tables that this migration would not "
            "copy: " + ", ".join(unexpected) + "."
        )

    missing = sorted(expected - names)

    if missing:
        raise SourceValidationError(
            f"Source {source} is missing required tables: "
            + ", ".join(missing) + "."
        )


def _check_columns(
    connection: sqlite3.Connection,
    spec: TableSpec,
    source: Path,
) -> None:
    rows = connection.execute(
        f'PRAGMA table_info("{spec.name}")'
    ).fetchall()
    actual = {row["name"] for row in rows}
    expected = set(spec.column_names)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)

    if missing or extra:
        details = []

        if missing:
            details.append("missing columns " + ", ".join(missing))

        if extra:
            details.append("unexpected columns " + ", ".join(extra))

        raise SourceValidationError(
            f"Source {source} table {spec.name!r} does not match the "
            "expected schema: " + "; ".join(details) + "."
        )


def _read_table(
    connection: sqlite3.Connection,
    spec: TableSpec,
) -> tuple[tuple, ...]:
    columns = ", ".join(f'"{name}"' for name in spec.column_names)
    order_by = ", ".join(f'"{name}"' for name in spec.key_columns)
    rows = connection.execute(
        f'SELECT {columns} FROM "{spec.name}" ORDER BY {order_by}'
    ).fetchall()
    return tuple(tuple(row) for row in rows)


def _validate_relationships(
    source: Path,
    rows: dict[str, tuple[tuple, ...]],
    keys: dict[str, frozenset[tuple]],
) -> None:
    for spec in TABLES:
        for reference in spec.references:
            parent_spec = TABLES_BY_NAME[reference.parent_table]

            # References in the baseline always point at a single-column key.
            if parent_spec.key_columns != (reference.parent_column,):
                raise SourceValidationError(
                    f"Unsupported reference from {spec.name} to a composite "
                    f"{reference.parent_table} key."
                )

            parent_values = frozenset(
                key[0] for key in keys[reference.parent_table]
            )
            child_index = spec.index_of(reference.column)
            # A null in a nullable reference (Batch B cards.assignee_id) is
            # "unassigned", not orphaned; it must not be counted as a
            # missing parent. NOT NULL references never yield null here
            # because validate_row already rejected nulls.
            missing = {
                row[child_index]
                for row in rows[spec.name]
                if row[child_index] is not None
                and row[child_index] not in parent_values
            }

            if missing:
                raise SourceValidationError(
                    f"Source {source} has {len(missing)} distinct "
                    f"{spec.name}.{reference.column} value(s) without a "
                    f"matching {reference.parent_table}."
                    f"{reference.parent_column}. Refusing to import orphaned "
                    "rows."
                )


def _validate_counters(
    source: Path,
    rows: dict[str, tuple[tuple, ...]],
) -> dict[str, int]:
    counters: dict[str, int] = {}

    for name, value in rows["counters"]:
        counters[name] = value

    for table, counter, column in (
        ("cards", CARD_COUNTER, "id"),
        ("comments", COMMENT_COUNTER, "id"),
    ):
        spec = TABLES_BY_NAME[table]
        index = spec.index_of(column)
        maximum = max((row[index] for row in rows[table]), default=0)
        value = counters.get(counter)

        if value is None:
            raise SourceValidationError(
                f"Source {source} is missing the {counter!r} counter row. "
                "Refusing to guess the next ID."
            )

        if value < maximum + 1:
            raise SourceValidationError(
                f"Source {source} counter {counter}={value} is not greater "
                f"than the highest {table}.{column} ({maximum}). Refusing to "
                "import inconsistent counters."
            )

    return counters


def read_sqlite_snapshot(path: str | os.PathLike) -> SourceSnapshot:
    """Read and validate every migrated table from a SQLite source."""

    source = _resolve_source(path)
    connection = None

    try:
        connection = _connect_read_only(source)
        # ``mode=ro`` prevents writes; query_only is defence in depth.
        connection.execute("PRAGMA query_only = ON")
        # A read transaction gives one consistent snapshot even if another
        # process is still reading the backup.
        connection.execute("BEGIN")

        names = _table_names(connection)
        _check_tables(names, source)

        rows: dict[str, tuple[tuple, ...]] = {}
        fingerprints: dict[str, str] = {}
        primary_keys: dict[str, frozenset[tuple]] = {}

        for spec in TABLES:
            _check_columns(connection, spec, source)
            table_rows = _read_table(connection, spec)
            fingerprint = RowFingerprint(spec.column_names)
            seen: set[tuple] = set()

            for ordinal, row in enumerate(table_rows, start=1):
                try:
                    validate_row(spec, row, ordinal)
                except DataValidationError as error:
                    raise SourceValidationError(
                        f"Source {source}: {error}"
                    ) from error

                key = tuple(row[index] for index in spec.key_indexes)

                if key in seen:
                    raise SourceValidationError(
                        f"Source {source} table {spec.name!r} contains a "
                        f"duplicate primary key at row {ordinal}."
                    )

                seen.add(key)
                fingerprint.update(row)

            rows[spec.name] = table_rows
            fingerprints[spec.name] = fingerprint.hexdigest
            primary_keys[spec.name] = frozenset(seen)

        _validate_relationships(source, rows, primary_keys)
        counters = _validate_counters(source, rows)

        return SourceSnapshot(
            path=source,
            rows=rows,
            row_counts={
                spec.name: len(rows[spec.name]) for spec in TABLES
            },
            fingerprints=fingerprints,
            primary_keys=primary_keys,
            counters=counters,
        )
    except sqlite3.Error as error:
        raise SourceValidationError(
            f"Could not read source SQLite database {source} "
            f"({type(error).__name__})."
        ) from error
    finally:
        if connection is not None:
            connection.close()
