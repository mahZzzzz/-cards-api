"""Dialect-neutral SQL execution helpers.

Production SQL is authored with ``?`` positional placeholders so the SQLite
path stays exactly as it is today. :func:`execute` recognises native
``sqlite3`` connections and passes them through unchanged; a future PostgreSQL
connection is routed through :func:`translate_placeholders`, which replaces
question marks with psycopg's ``%s`` placeholders.

This module never opens a connection and never changes SQL semantics.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Sequence


SQLITE_BACKEND = "sqlite"
POSTGRESQL_BACKEND = "postgresql"

# A sentinel lets execute() preserve the exact sqlite3 call shape: no
# parameters means connection.execute(sql), not connection.execute(sql, ()).
_NO_PARAMS = object()


def _infer_backend(connection) -> str:
    """Return the backend implied by a connection object.

    Native SQLite connections are detected explicitly. A future PostgreSQL
    adapter is not a ``sqlite3.Connection`` and therefore selects the
    PostgreSQL path.
    """

    if isinstance(connection, sqlite3.Connection):
        return SQLITE_BACKEND

    return POSTGRESQL_BACKEND


def translate_placeholders(
    sql: str,
    backend: str,
    *,
    escape_percent: bool = True,
) -> str:
    """Translate ``?`` placeholders for the selected backend.

    SQLite returns the statement byte-for-byte. PostgreSQL replaces
    unprotected question marks with ``%s``; when ``escape_percent`` is true,
    literal percent signs are doubled so psycopg does not read them as format
    markers.

    Question marks inside single-quoted strings, quoted identifiers, dollar
    quotes, and comments are left untouched.
    """

    if backend == SQLITE_BACKEND:
        return sql

    if backend != POSTGRESQL_BACKEND:
        raise ValueError(f"Unsupported SQL backend: {backend!r}")

    return _translate_postgres(sql, escape_percent=escape_percent)


def execute(
    connection,
    sql: str,
    params: Sequence[Any] | None | object = _NO_PARAMS,
    *,
    backend: str | None = None,
):
    """Execute a statement through the correct dialect path.

    SQLite keeps the caller's exact SQL and parameters and returns the native
    cursor. PostgreSQL receives translated placeholders and escaped literal
    percent signs when parameters are supplied.
    """

    resolved_backend = backend or _infer_backend(connection)
    has_params = params is not _NO_PARAMS and params is not None

    if resolved_backend == SQLITE_BACKEND:
        if has_params:
            return connection.execute(sql, params)

        return connection.execute(sql)

    translated = translate_placeholders(
        sql,
        resolved_backend,
        escape_percent=has_params,
    )

    if has_params:
        return connection.execute(translated, params)

    return connection.execute(translated)


def _translate_postgres(sql: str, *, escape_percent: bool) -> str:
    """Rewrite PostgreSQL placeholders while respecting SQL lexical states."""

    output: list[str] = []
    index = 0
    length = len(sql)
    state = "normal"
    block_depth = 0
    dollar_tag = ""

    while index < length:
        char = sql[index]
        following = sql[index + 1] if index + 1 < length else ""

        if state == "normal":
            if char == "'":
                state = "single"
                output.append(char)
                index += 1
                continue

            if char == '"':
                state = "double"
                output.append(char)
                index += 1
                continue

            if char == "`":
                state = "backtick"
                output.append(char)
                index += 1
                continue

            if char == "[":
                state = "bracket"
                output.append(char)
                index += 1
                continue

            if char == "-" and following == "-":
                state = "line"
                output.append("--")
                index += 2
                continue

            if char == "/" and following == "*":
                state = "block"
                block_depth = 1
                output.append("/*")
                index += 2
                continue

            if char == "$":
                tag = _dollar_quote_tag(sql, index)

                if tag is not None:
                    state = "dollar"
                    dollar_tag = tag
                    output.append(tag)
                    index += len(tag)
                    continue

                output.append(char)
                index += 1
                continue

            if char == "?":
                output.append("%s")
                index += 1
                continue

            if char == "%" and escape_percent:
                output.append("%%")
                index += 1
                continue

            output.append(char)
            index += 1
            continue

        if state == "single":
            if char == "'":
                if following == "'":
                    output.append("''")
                    index += 2
                    continue

                state = "normal"
            elif char == "%" and escape_percent:
                output.append("%%")
                index += 1
                continue

            output.append(char)
            index += 1
            continue

        if state in {"double", "backtick"}:
            quote = '"' if state == "double" else "`"

            if char == quote:
                if following == quote:
                    output.append(quote + quote)
                    index += 2
                    continue

                state = "normal"
            elif char == "%" and escape_percent:
                output.append("%%")
                index += 1
                continue

            output.append(char)
            index += 1
            continue

        if state == "bracket":
            if char == "]":
                if following == "]":
                    output.append("]]")
                    index += 2
                    continue

                state = "normal"
            elif char == "%" and escape_percent:
                output.append("%%")
                index += 1
                continue

            output.append(char)
            index += 1
            continue

        if state == "line":
            if char == "\n":
                state = "normal"
            elif char == "%" and escape_percent:
                output.append("%%")
                index += 1
                continue

            output.append(char)
            index += 1
            continue

        if state == "block":
            if char == "*" and following == "/":
                block_depth -= 1
                output.append("*/")
                index += 2

                if block_depth == 0:
                    state = "normal"

                continue

            if char == "/" and following == "*":
                block_depth += 1
                output.append("/*")
                index += 2
                continue

            if char == "%" and escape_percent:
                output.append("%%")
                index += 1
                continue

            output.append(char)
            index += 1
            continue

        # state == "dollar"
        if sql.startswith(dollar_tag, index):
            output.append(dollar_tag)
            index += len(dollar_tag)
            state = "normal"
            continue

        if char == "%" and escape_percent:
            output.append("%%")
            index += 1
            continue

        output.append(char)
        index += 1

    return "".join(output)


def _dollar_quote_tag(sql: str, start: int) -> str | None:
    """Return the ``$tag$`` opener at ``start``, or None if it is not one."""

    if start > 0:
        previous = sql[start - 1]

        # A dollar sign inside an identifier is not a quote opener.
        if previous.isalnum() or previous in {"_", "$"}:
            return None

    end = sql.find("$", start + 1)

    if end == -1:
        return None

    tag = sql[start + 1:end]

    if tag and not (tag[0].isalpha() or tag[0] == "_"):
        return None

    if any(not (character.isalnum() or character == "_") for character in tag):
        return None

    return sql[start:end + 1]
