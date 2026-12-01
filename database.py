
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "cards.db"

CARD_COUNTER = "next_card_id"
COMMENT_COUNTER = "next_comment_id"

# Keep rate-limit storage bounded even under username/IP spraying.
LOGIN_ATTEMPT_MAX_ROWS = 10_000

# Separate from login_attempts: AI quotas must never lock out logins.
AI_USAGE_MAX_ROWS = 10_000


def get_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _seed_counter(connection, name: str, table: str):
    """Ensure a counter is at least one greater than the largest stored ID."""

    maximum = connection.execute(
        f"SELECT COALESCE(MAX(id), 0) FROM {table}"
    ).fetchone()[0]
    minimum = maximum + 1

    row = connection.execute(
        "SELECT value FROM counters WHERE name = ?",
        (name,),
    ).fetchone()

    if row is None:
        connection.execute(
            "INSERT INTO counters (name, value) VALUES (?, ?)",
            (name, minimum),
        )
    elif row["value"] < minimum:
        connection.execute(
            "UPDATE counters SET value = ? WHERE name = ?",
            (minimum, name),
        )


def _bump_counter(connection, name: str, minimum: int):
    """Raise a counter to at least the supplied minimum value."""

    row = connection.execute(
        "SELECT value FROM counters WHERE name = ?",
        (name,),
    ).fetchone()

    if row is None:
        connection.execute(
            "INSERT INTO counters (name, value) VALUES (?, ?)",
            (name, minimum),
        )
    elif row["value"] < minimum:
        connection.execute(
            "UPDATE counters SET value = ? WHERE name = ?",
            (minimum, name),
        )


def _get_counter(connection, name: str) -> int:
    row = connection.execute(
        "SELECT value FROM counters WHERE name = ?",
        (name,),
    ).fetchone()
    return row["value"] if row is not None else 1


def initialize_database():
    """Create database tables if they do not exist."""

    connection = get_connection()

    try:
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS cards (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'spec',
                    assignee TEXT
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS comments (
                    id INTEGER PRIMARY KEY,
                    card_id INTEGER NOT NULL,
                    author TEXT NOT NULL,
                    text TEXT NOT NULL,
                    FOREIGN KEY (card_id) REFERENCES cards(id)
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS counters (
                    name TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
                )
            """)

            # Authentication tables. These are additive only and never
            # touch existing cards, comments, or counters.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                        CHECK (role IN ('admin', 'member')),
                    created_at TEXT NOT NULL
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS login_attempts (
                    attempt_key TEXT PRIMARY KEY,
                    failed_count INTEGER NOT NULL,
                    window_started_at TEXT NOT NULL,
                    locked_until TEXT
                )
            """)

            # AI quotas are scoped to the authenticated user and route.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS ai_usage (
                    user_id INTEGER NOT NULL,
                    route TEXT NOT NULL,
                    window_started_at INTEGER NOT NULL,
                    request_count INTEGER NOT NULL,
                    PRIMARY KEY (user_id, route)
                )
            """)

            # Existing databases created before the counters table must
            # continue IDs from their highest stored IDs.
            _seed_counter(connection, CARD_COUNTER, "cards")
            _seed_counter(connection, COMMENT_COUNTER, "comments")
    finally:
        connection.close()


def create_card(card: dict):
    """Insert a new card and advance the persistent card ID counter."""

    connection = get_connection()

    try:
        with connection:
            connection.execute(
                """
                INSERT INTO cards (
                    id, title, description, status, assignee
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    card["id"],
                    card["title"],
                    card["description"],
                    card["status"],
                    card.get("assignee"),
                ),
            )
            _bump_counter(
                connection,
                CARD_COUNTER,
                card["id"] + 1,
            )
    finally:
        connection.close()


def save_card(card: dict):
    """Insert or update a card in SQLite."""

    connection = get_connection()

    try:
        with connection:
            connection.execute(
                """
                INSERT INTO cards (
                    id, title, description, status, assignee
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    status = excluded.status,
                    assignee = excluded.assignee
                """,
                (
                    card["id"],
                    card["title"],
                    card["description"],
                    card["status"],
                    card.get("assignee"),
                ),
            )
    finally:
        connection.close()


def load_cards():
    """Load all saved cards from SQLite."""

    connection = get_connection()

    try:
        rows = connection.execute(
            "SELECT * FROM cards ORDER BY id"
        ).fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


def create_comment(comment: dict):
    """Insert a new comment and advance the persistent comment ID counter."""

    connection = get_connection()

    try:
        with connection:
            connection.execute(
                """
                INSERT INTO comments (
                    id, card_id, author, text
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    comment["id"],
                    comment["card_id"],
                    comment["author"],
                    comment["text"],
                ),
            )
            _bump_counter(
                connection,
                COMMENT_COUNTER,
                comment["id"] + 1,
            )
    finally:
        connection.close()


def load_comments():
    """Load all saved comments from SQLite."""

    connection = get_connection()

    try:
        rows = connection.execute(
            "SELECT * FROM comments ORDER BY id"
        ).fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


def delete_card(card_id: int) -> bool:
    """Delete a card together with its comments in one transaction."""

    connection = get_connection()

    try:
        with connection:
            connection.execute(
                "DELETE FROM comments WHERE card_id = ?",
                (card_id,),
            )
            cursor = connection.execute(
                "DELETE FROM cards WHERE id = ?",
                (card_id,),
            )
    finally:
        connection.close()

    return cursor.rowcount > 0


def get_next_ids():
    """Return the persisted next card and comment IDs."""

    connection = get_connection()

    try:
        return (
            _get_counter(connection, CARD_COUNTER),
            _get_counter(connection, COMMENT_COUNTER),
        )
    finally:
        connection.close()


def create_user(
    username: str,
    password_hash: str,
    role: str,
    created_at: str,
) -> int:
    """Insert an authentication user and return its ID."""

    connection = get_connection()

    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, created_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (username, password_hash, role, created_at),
            )
    finally:
        connection.close()

    return cursor.lastrowid


def get_user_by_username(username: str):
    """Return a user row by username, or None."""

    connection = get_connection()

    try:
        row = connection.execute(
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
        row = connection.execute(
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
        return connection.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]
    finally:
        connection.close()


def update_user_password_hash(user_id: int, password_hash: str) -> bool:
    """Replace a user's stored password hash. Returns True when updated."""

    connection = get_connection()

    try:
        with connection:
            cursor = connection.execute(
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
            connection.execute(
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
        row = connection.execute(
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
            connection.execute(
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
            connection.execute(
                "DELETE FROM sessions WHERE expires_at <= ?",
                (now_iso,),
            )
    finally:
        connection.close()


def get_login_attempt(attempt_key: str):
    """Return the rate-limit record for a key, or None."""

    connection = get_connection()

    try:
        row = connection.execute(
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
            connection.execute(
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
            connection.execute(
                """
                DELETE FROM login_attempts
                WHERE window_started_at <= ?
                  AND (locked_until IS NULL OR locked_until <= ?)
                """,
                (window_start_iso, now_iso),
            )

            total = connection.execute(
                "SELECT COUNT(*) FROM login_attempts"
            ).fetchone()[0]

            if total > max_rows:
                connection.execute(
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
            connection.execute(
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

    try:
        # Serialize the read/check/write sequence across processes.
        connection.execute("BEGIN IMMEDIATE")

        # Expire stale windows and cap the table under abuse.
        connection.execute(
            "DELETE FROM ai_usage WHERE window_started_at <= ?",
            (now_epoch - longest_window,),
        )

        total = connection.execute(
            "SELECT COUNT(*) FROM ai_usage"
        ).fetchone()[0]

        if total > AI_USAGE_MAX_ROWS:
            connection.execute(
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
            row = connection.execute(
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
            connection.execute(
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
    print("SQLite database initialized successfully!")
