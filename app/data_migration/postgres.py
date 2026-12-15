"""PostgreSQL target adapter for the data migration.

The psycopg driver is imported lazily so the package, the CLI help, the dry
run and the whole test suite work without it. A live server is never contacted
by application startup or by ordinary tests.

Every write participates in one explicit transaction. Any failure is wrapped
in :class:`TargetWriteError` without copying driver messages, which can contain
column values (for example a token hash on a unique violation).
"""

from __future__ import annotations

import re
from typing import Iterable, Sequence

from .engine import redact_database_url, validate_target_url
from .spec import (
    TABLES_BY_NAME,
    TargetConfigurationError,
    TargetValidationError,
    TargetWriteError,
)

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote(identifier: str) -> str:
    if not _IDENTIFIER.match(identifier):
        raise TargetValidationError(
            "Refusing to interpolate an unsafe SQL identifier."
        )

    return f'"{identifier}"'


def open_target(url: str) -> "PostgresTarget":
    """Open a PostgreSQL target or raise a safe configuration error."""

    validate_target_url(url)

    try:
        import psycopg
    except ImportError as error:
        raise TargetConfigurationError(
            "The psycopg PostgreSQL driver is not installed. Install it only "
            'when a verified server is available: python -m pip install '
            '"psycopg[binary]". The offline --dry-run mode does not need it.'
        ) from error

    try:
        connection = psycopg.connect(url)
    except Exception as error:
        raise TargetConfigurationError(
            "Could not connect to the PostgreSQL target "
            f"({type(error).__name__}). Check the server, database name and "
            "credentials outside this command; the URL is not echoed."
        ) from error

    return PostgresTarget(connection, redact_database_url(url))


class PostgresTarget:
    """Expose the migration engine's target protocol over psycopg."""

    def __init__(self, connection, description: str):
        self._connection = connection
        self._description = description

    def describe(self) -> str:
        return self._description

    def get_revision(self) -> str | None:
        try:
            cursor = self._connection.cursor()

            try:
                cursor.execute(
                    "SELECT version_num FROM alembic_version "
                    "ORDER BY version_num"
                )
                rows = cursor.fetchall()
            finally:
                cursor.close()
        except Exception:
            # A missing alembic_version aborts the read transaction. Roll back
            # so the caller can still report a clear preflight error.
            self._connection.rollback()
            return None

        if not rows:
            return None

        return ",".join(str(row[0]) for row in rows)

    def get_table_columns(
        self,
        table: str,
    ) -> tuple[str, ...] | None:
        try:
            cursor = self._connection.cursor()

            try:
                cursor.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = %s
                    ORDER BY ordinal_position
                    """,
                    (table,),
                )
                rows = cursor.fetchall()
            finally:
                cursor.close()
        except Exception as error:
            raise TargetValidationError(
                f"Could not inspect target table {table!r} "
                f"({type(error).__name__})."
            ) from error

        if not rows:
            return None

        return tuple(str(row[0]) for row in rows)

    def count_rows(self, table: str) -> int:
        try:
            cursor = self._connection.cursor()

            try:
                cursor.execute(f"SELECT COUNT(*) FROM {_quote(table)}")
                row = cursor.fetchone()
            finally:
                cursor.close()
        except Exception as error:
            raise TargetValidationError(
                f"Could not count rows in target table {table!r} "
                f"({type(error).__name__})."
            ) from error

        return int(row[0]) if row is not None else 0

    def iter_rows(
        self,
        table: str,
        columns: Sequence[str],
        order_by: Sequence[str],
    ) -> Iterable[tuple]:
        select = ", ".join(_quote(column) for column in columns)
        spec = TABLES_BY_NAME[table]
        ordering = ", ".join(
            (
                f'{_quote(column)} COLLATE "C"'
                if spec.columns[spec.index_of(column)].kind == "text"
                else _quote(column)
            )
            for column in order_by
        )
        sql = (
            f"SELECT {select} FROM {_quote(table)} "
            f"ORDER BY {ordering}"
        )
        cursor = self._connection.cursor()

        try:
            cursor.execute(sql)

            for row in cursor:
                yield tuple(row)
        except Exception as error:
            raise TargetValidationError(
                f"Could not read target table {table!r} for verification "
                f"({type(error).__name__})."
            ) from error
        finally:
            cursor.close()

    def begin(self) -> None:
        try:
            # End any read transaction opened by the preflight queries, then
            # start a fresh explicit transaction.
            self._connection.rollback()
            self._connection.autocommit = False
        except Exception as error:
            raise TargetWriteError(
                "Could not start the target transaction "
                f"({type(error).__name__})."
            ) from error

    def acquire_exclusive_lock(self, tables: Sequence[str]) -> None:
        if not tables:
            return

        clause = ", ".join(_quote(table) for table in tables)

        try:
            cursor = self._connection.cursor()

            try:
                cursor.execute(
                    f"LOCK TABLE {clause} IN EXCLUSIVE MODE"
                )
            finally:
                cursor.close()
        except Exception as error:
            raise TargetWriteError(
                "Could not lock the target tables for a consistent import "
                f"({type(error).__name__}). Ensure the migration role may "
                "lock them."
            ) from error

    def insert_rows(
        self,
        table: str,
        columns: Sequence[str],
        rows: Sequence[tuple],
    ) -> None:
        if not rows:
            return

        column_list = ", ".join(_quote(column) for column in columns)
        placeholders = ", ".join("%s" for _ in columns)
        sql = (
            f"INSERT INTO {_quote(table)} ({column_list}) "
            f"VALUES ({placeholders})"
        )
        cursor = self._connection.cursor()

        try:
            cursor.executemany(sql, [tuple(row) for row in rows])
        except Exception as error:
            # Do not copy driver detail: PostgreSQL unique-violation messages
            # can include the conflicting value.
            raise TargetWriteError(
                f"Inserting into {table!r} failed "
                f"({type(error).__name__}); the transaction will be rolled "
                "back."
            ) from error
        finally:
            cursor.close()

    def set_sequence_next_value(
        self,
        table: str,
        column: str,
        next_value: int,
    ) -> None:
        try:
            cursor = self._connection.cursor()

            try:
                cursor.execute(
                    """
                    SELECT setval(
                        pg_get_serial_sequence(%s, %s), %s, false
                    )
                    """,
                    (table, column, next_value),
                )
                row = cursor.fetchone()
            finally:
                cursor.close()
        except Exception as error:
            raise TargetWriteError(
                f"Could not advance the serial sequence for "
                f"{table}.{column} ({type(error).__name__})."
            ) from error

        if row is None or row[0] is None:
            raise TargetWriteError(
                f"No PostgreSQL serial sequence exists for "
                f"{table}.{column}; cannot preserve ID continuity."
            )

    def commit(self) -> None:
        try:
            self._connection.commit()
        except Exception as error:
            raise TargetWriteError(
                "Could not confirm whether the target transaction was committed "
                f"({type(error).__name__}). Check the target database state "
                "before retrying the migration."
            ) from error

    def rollback(self) -> None:
        try:
            self._connection.rollback()
        except Exception as error:
            raise TargetWriteError(
                f"Could not roll back the target transaction "
                f"({type(error).__name__})."
            ) from error

    def close(self) -> None:
        try:
            self._connection.close()
        except Exception:
            pass
