"""Migration orchestration, target validation and verification.

The engine depends only on the :class:`MigrationTarget` protocol. The real
PostgreSQL adapter lives in :mod:`app.data_migration.postgres`; tests inject an
in-memory fake so no server or driver is required.

Write mode runs every insert inside one target transaction:

1. preflight: revision, schema and emptiness before opening the transaction;
2. ``begin`` + ``LOCK TABLE ... IN EXCLUSIVE MODE``;
3. emptiness re-check under the lock;
4. inserts in dependency order, sequence adjustment, verification;
5. commit only if every check passes, otherwise rollback.

Dry-run mode performs the same read-only preflight and planning but never calls
``begin``, ``insert_rows`` or ``commit``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Protocol, Sequence
from urllib.parse import quote, urlsplit

from .spec import (
    EXPECTED_ALEMBIC_REVISION,
    TABLES,
    DataValidationError,
    MigrationVerificationError,
    RowFingerprint,
    SourceSnapshot,
    TargetConfigurationError,
    TargetNotEmptyError,
    TargetValidationError,
    planned_sequence_next_values,
    read_sqlite_snapshot,
    validate_row,
)

TARGET_SCHEMES = frozenset(
    {"postgres", "postgresql", "postgresql+psycopg"}
)


class MigrationTarget(Protocol):
    """The small target surface the engine needs."""

    def describe(self) -> str: ...

    def get_revision(self) -> str | None: ...

    def get_table_columns(self, table: str) -> tuple[str, ...] | None: ...

    def count_rows(self, table: str) -> int: ...

    def iter_rows(
        self,
        table: str,
        columns: Sequence[str],
        order_by: Sequence[str],
    ) -> Iterable[tuple]: ...

    def begin(self) -> None: ...

    def acquire_exclusive_lock(self, tables: Sequence[str]) -> None: ...

    def insert_rows(
        self,
        table: str,
        columns: Sequence[str],
        rows: Sequence[tuple],
    ) -> None: ...

    def set_sequence_next_value(
        self,
        table: str,
        column: str,
        next_value: int,
    ) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class MigrationReport:
    """A safe, secret-free summary of a dry run or committed migration."""

    dry_run: bool
    source_path: str
    target: str | None
    target_checked: bool
    revision: str | None
    row_counts: dict[str, int]
    counters: dict[str, int]
    sequence_next_values: dict[str, int]
    target_row_counts: dict[str, int] | None = None
    committed: bool = False

    def to_text(self) -> str:
        lines: list[str] = []

        if self.dry_run:
            lines.append("DRY RUN: no changes were written to the target.")
        elif self.committed:
            lines.append("Migration committed.")
        else:
            lines.append("Migration not committed.")

        lines.append(f"Source (read-only): {self.source_path}")

        if self.target_checked:
            lines.append(f"Target: {self.target or '<unnamed>'}")
            lines.append(f"Target Alembic revision: {self.revision}")
        else:
            lines.append(
                "Target preflight: skipped (dry run without --check-target)."
            )

        lines.append("Rows to migrate:")
        for spec in TABLES:
            lines.append(
                f"  {spec.name}: {self.row_counts.get(spec.name, 0)}"
            )

        if self.counters:
            rendered = ", ".join(
                f"{name}={value}"
                for name, value in sorted(self.counters.items())
            )
            lines.append(f"Counters: {rendered}")

        if self.sequence_next_values:
            rendered = ", ".join(
                f"{name} -> {value}"
                for name, value in sorted(
                    self.sequence_next_values.items()
                )
            )
            lines.append(f"Next serial values: {rendered}")

        return "\n".join(lines)


def validate_target_url(url: str) -> str:
    """Validate a PostgreSQL target URL without echoing credentials."""

    if url is None or not str(url).strip():
        raise TargetConfigurationError(
            "A PostgreSQL target URL is required."
        )

    raw = str(url).strip()

    try:
        parsed = urlsplit(raw)
    except ValueError as error:
        raise TargetConfigurationError(
            "The target database URL is not a valid URL."
        ) from error

    scheme = parsed.scheme.casefold()

    if scheme not in TARGET_SCHEMES:
        raise TargetConfigurationError(
            "The target URL must use a PostgreSQL scheme "
            f"({', '.join(sorted(TARGET_SCHEMES))}). SQLite is not a "
            "supported migration target."
        )

    try:
        parsed.port
    except ValueError as error:
        raise TargetConfigurationError(
            "The target database URL has an invalid port."
        ) from error

    if parsed.fragment:
        raise TargetConfigurationError(
            "The target database URL must not include a fragment."
        )

    if not parsed.path.strip("/"):
        raise TargetConfigurationError(
            "The target database URL must include a database name."
        )

    return raw


def redact_database_url(url: str) -> str:
    """Return a log-safe target description with no password or query."""

    try:
        parsed = urlsplit(str(url))
    except ValueError:
        return "<invalid target URL>"

    scheme = parsed.scheme or "postgresql"
    userinfo = ""

    if parsed.username is not None:
        userinfo = quote(parsed.username, safe="") + ":***@"

    host = parsed.hostname or ""

    if ":" in host:
        host = f"[{host}]"

    try:
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:
        port = ""

    path = parsed.path or ""
    query = "?<redacted>" if parsed.query else ""

    return f"{scheme}://{userinfo}{host}{port}{path}{query}"


def _preflight_target(
    target: MigrationTarget,
    expected_revision: str,
) -> str:
    revision = target.get_revision()

    if not revision:
        raise TargetValidationError(
            "The target is not prepared by Alembic: alembic_version is "
            "missing or empty. Run the Alembic baseline upgrade first."
        )

    if revision != expected_revision:
        raise TargetValidationError(
            f"The target schema revision is {revision!r}; expected "
            f"{expected_revision!r}. Apply the matching Alembic revision "
            "before migrating."
        )

    for spec in TABLES:
        columns = target.get_table_columns(spec.name)

        if columns is None:
            raise TargetValidationError(
                f"The target is missing table {spec.name!r}."
            )

        actual = set(columns)
        expected = set(spec.column_names)
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)

        if missing or extra:
            details: list[str] = []

            if missing:
                details.append("missing columns " + ", ".join(missing))

            if extra:
                details.append("unexpected columns " + ", ".join(extra))

            raise TargetValidationError(
                f"The target table {spec.name!r} does not match the Alembic "
                "baseline: " + "; ".join(details) + "."
            )

    return revision


def _target_row_counts(target: MigrationTarget) -> dict[str, int]:
    return {spec.name: target.count_rows(spec.name) for spec in TABLES}


def _ensure_empty(counts: dict[str, int]) -> None:
    nonempty = {
        table: count for table, count in counts.items() if count > 0
    }

    if nonempty:
        rendered = ", ".join(
            f"{table}={count}" for table, count in nonempty.items()
        )
        raise TargetNotEmptyError(
            "The target already contains application rows ("
            + rendered
            + "). Refusing to overwrite or create a duplicate import. "
            "Recreate the target schema from Alembic and rerun."
        )


def _verify_target(
    target: MigrationTarget,
    snapshot: SourceSnapshot,
) -> None:
    """Verify IDs, content, relationships and counters after insertion."""

    problems: list[str] = []
    target_fingerprints: dict[str, str] = {}
    target_keys: dict[str, set[tuple]] = {}
    reference_values: dict[tuple[str, str], set] = {}
    target_counters: dict[str, int] = {}

    for spec in TABLES:
        fingerprint = RowFingerprint(spec.column_names)
        keys: set[tuple] = set()
        count = 0
        rows = target.iter_rows(
            spec.name,
            spec.column_names,
            spec.key_columns,
        )

        try:
            for row in rows:
                count += 1

                try:
                    validate_row(spec, row, count)
                except DataValidationError as error:
                    problems.append(f"Target {error}")
                    continue

                fingerprint.update(row)
                key = tuple(row[index] for index in spec.key_indexes)
                keys.add(key)

                for reference in spec.references:
                    reference_value = row[spec.index_of(reference.column)]

                    # A null in a nullable reference (Batch B cards.assignee_id)
                    # means "unassigned", not "orphaned"; a null in a NOT NULL
                    # reference was already rejected by validate_row above.
                    if reference_value is None:
                        continue

                    reference_values.setdefault(
                        (spec.name, reference.column),
                        set(),
                    ).add(reference_value)

                if spec.name == "counters":
                    target_counters[row[0]] = row[1]
        finally:
            close = getattr(rows, "close", None)

            if close is not None:
                close()

        target_fingerprints[spec.name] = fingerprint.hexdigest
        target_keys[spec.name] = keys

        expected_count = snapshot.row_counts[spec.name]

        if count != expected_count:
            problems.append(
                f"Target {spec.name}: expected {expected_count} rows, "
                f"found {count}"
            )

        if fingerprint.hexdigest != snapshot.fingerprints[spec.name]:
            problems.append(
                f"Target {spec.name}: row content or IDs differ from the "
                "source"
            )

    for spec in TABLES:
        for reference in spec.references:
            values = reference_values.get((spec.name, reference.column), set())
            parent_values = {
                key[0] for key in target_keys[reference.parent_table]
            }
            missing = values - parent_values

            if missing:
                problems.append(
                    f"Target {spec.name}.{reference.column} has "
                    f"{len(missing)} orphaned value(s) without a matching "
                    f"{reference.parent_table}.{reference.parent_column}"
                )

    if target_counters != snapshot.counters:
        problems.append(
            "Target counters do not match the source counters"
        )

    if problems:
        rendered = "; ".join(problems[:10])

        if len(problems) > 10:
            rendered += f"; and {len(problems) - 10} more problem(s)"

        raise MigrationVerificationError(
            "Target verification failed: " + rendered + "."
        )


def migrate(
    source_path: str,
    target: MigrationTarget | None = None,
    *,
    dry_run: bool = False,
    expected_revision: str = EXPECTED_ALEMBIC_REVISION,
) -> MigrationReport:
    """Plan and optionally execute a SQLite to PostgreSQL migration.

    ``target`` may be ``None`` only for an offline dry run, in which case the
    source is validated and reported without any target connection.
    """

    if target is None and not dry_run:
        raise TargetConfigurationError(
            "A target connection is required unless --dry-run is used."
        )

    snapshot = read_sqlite_snapshot(source_path)
    sequence_values = planned_sequence_next_values(snapshot)
    revision: str | None = None
    target_counts: dict[str, int] | None = None
    target_description: str | None = None

    if target is not None:
        revision = _preflight_target(target, expected_revision)
        target_counts = _target_row_counts(target)
        _ensure_empty(target_counts)
        target_description = target.describe()

    report = MigrationReport(
        dry_run=dry_run,
        source_path=str(snapshot.path),
        target=target_description,
        target_checked=target is not None,
        revision=revision,
        row_counts=dict(snapshot.row_counts),
        counters=dict(snapshot.counters),
        sequence_next_values={
            f"{table}.{column}": value
            for (table, column), value in sequence_values.items()
        },
        target_row_counts=target_counts,
    )

    if dry_run:
        return report

    assert target is not None

    try:
        target.begin()
        target.acquire_exclusive_lock(tuple(spec.name for spec in TABLES))

        # Re-check under the lock: another writer could have inserted rows
        # between the preflight and this transaction.
        _ensure_empty(_target_row_counts(target))

        for spec in TABLES:
            target.insert_rows(
                spec.name,
                spec.column_names,
                snapshot.rows[spec.name],
            )

        _verify_target(target, snapshot)

        for (table, column), value in sequence_values.items():
            target.set_sequence_next_value(table, column, value)

        target.commit()
    except BaseException:
        # A failed insert or verification must never commit a partial import.
        # psycopg's rollback also ends the transaction-scoped table lock. If
        # rollback itself fails, keep the original failure and let the caller
        # close the connection, which also discards an open transaction.
        try:
            target.rollback()
        except Exception:
            pass

        raise

    return replace(report, committed=True)
