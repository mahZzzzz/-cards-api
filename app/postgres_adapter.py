"""PostgreSQL DB-API connection and row adapter.

This is preparation for the future PostgreSQL backend. It does not open a
connection and is not wired into :func:`database.get_connection` yet; runtime
PostgreSQL connections stay disabled until SQL dialect compatibility is
complete.

The adapter normalises the small DB-API surface the application already uses:
execute without or with parameters, commit/rollback/close, ``with`` blocks,
and rows that support ``row["column"]``, ``row[0]`` and ``dict(row)``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


_NO_PARAMS = object()


class Row(dict):
    """Dictionary row with SQLite-style positional access."""

    def __init__(self, columns: Sequence[str], values: Sequence[Any]):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]

        if isinstance(key, slice):
            return self._values[key]

        return super().__getitem__(key)


class Cursor:
    """Wrap a DB-API cursor and convert rows into :class:`Row` objects."""

    def __init__(self, cursor):
        self._cursor = cursor
        self._columns = tuple(
            column[0] for column in (cursor.description or ())
        )

    @property
    def description(self):
        return self._cursor.description

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def fetchone(self):
        row = self._cursor.fetchone()

        if row is None:
            return None

        return self._wrap(row)

    def fetchall(self) -> list[Row]:
        return [self._wrap(row) for row in self._cursor.fetchall()]

    def fetchmany(self, size: int | None = None) -> list[Row]:
        if size is None:
            rows = self._cursor.fetchmany()
        else:
            rows = self._cursor.fetchmany(size)

        return [self._wrap(row) for row in rows]

    def __iter__(self):
        for row in self._cursor:
            yield self._wrap(row)

    def close(self) -> None:
        self._cursor.close()

    def _wrap(self, row):
        if isinstance(row, Row):
            return row

        if isinstance(row, Mapping):
            if self._columns:
                values = tuple(row[column] for column in self._columns)
            else:
                return Row(tuple(row.keys()), tuple(row.values()))
        else:
            values = tuple(row)

        if not self._columns:
            return row

        return Row(self._columns, values)


class PostgresConnection:
    """Expose the DB-API surface used by the application."""

    def __init__(self, connection):
        self._connection = connection

    def execute(
        self,
        sql: str,
        params: Sequence[Any] | object = _NO_PARAMS,
    ) -> Cursor:
        if params is _NO_PARAMS:
            cursor = self._connection.execute(sql)
        else:
            cursor = self._connection.execute(sql, params)

        return Cursor(cursor)

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "PostgresConnection":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()

        return False
