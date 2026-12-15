"""PostgreSQL runtime Batch A: live end-to-end FastAPI tests (explicit opt-in).

This module drives the real application (``app.main.app``) over HTTP against a
real PostgreSQL server. It complements, and deliberately does not duplicate,
the repository-level suite in ``tests/test_postgres_live.py``: here the unit
under test is the ASGI stack plus persistence -- FastAPI startup/lifespan,
authentication routes, card and comment routes, login rate limiting and the AI
quota gate -- while the assertions that only make sense against raw SQL stay in
Batch 2.

Safety contract
---------------
* The suite is inert unless ``DATABASE_ALLOW_POSTGRES_IN_TESTS=1`` is set, so
  ordinary pytest runs skip every test in this file.
* Only the disposable ``cards_api_test`` database may be targeted. The URL, the
  live backend guard fixture and the connection helper below all enforce that;
  a SQLite or other-database target fails rather than silently running.
* Every row this suite writes carries a per-test unique ``pytest-api-<uuid>``
  marker. Teardown deletes exactly those rows (and the login-attempt keys built
  from this test's synthetic client address). Counters stay advanced and
  unrelated rows are never touched.
* The application's ``DATABASE_URL`` is changed only inside the test through
  ``monkeypatch``, and the original SQLite ``cards.db`` is never opened.
* No external AI provider is contacted: the assistant entry point is stubbed
  with ``monkeypatch`` so the quota gate is exercised without a network call.

Opt-in requirements and the safe manual command are documented in
``tests/test_postgres_live.py``; the same environment variables apply here.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import database
import app.main as main_module
import app.state as app_state
from app import auth
from app.postgres_adapter import PostgresConnection
from app.sql import execute as execute_sql
from conftest import TEST_PASSWORD

# Reuse the Batch 2 harness instead of re-implementing it: URL selection, the
# opt-in/driver rules, the target validation and the payload helper.
import test_postgres_live as live
from test_postgres_live import card_payload, live_postgres

pytestmark = pytest.mark.skipif(
    live.skip_reason(
        live.configured_url(),
        live.opted_in(),
        live.driver_available(),
    )
    is not None,
    reason=(
        live.skip_reason(
            live.configured_url(),
            live.opted_in(),
            live.driver_available(),
        )
        or ""
    ),
)

CREATED_AT = "2026-01-01T00:00:00+00:00"
WRONG_PASSWORD = "wrong-password-never-valid"


@pytest.fixture(autouse=True)
def live_api_backend(live_postgres):
    """Force the reused Batch 2 backend guard to run before every test here.

    ``live_postgres`` validates the configured URL, re-checks that
    ``database.get_connection()`` really returns the PostgreSQL adapter, that
    ``current_database()`` is ``cards_api_test`` and that the Alembic baseline
    tables exist. Depending on it explicitly keeps this module correct even if
    the reused fixture ever stops being autouse in its own module.
    """

    yield


def _live_connection() -> PostgresConnection:
    """Return a live PostgreSQL connection or fail: SQLite is never accepted."""

    connection = database.get_connection()

    if not isinstance(connection, PostgresConnection):
        connection.close()
        pytest.fail(
            "The live HTTP suite must use the PostgreSQL adapter, not SQLite."
        )

    return connection


def _fetch(sql: str, params: tuple | None = None) -> list[dict]:
    """Run a read-only statement on PostgreSQL and return plain dicts."""

    connection = _live_connection()

    try:
        cursor = (
            execute_sql(connection, sql)
            if params is None
            else execute_sql(connection, sql, params)
        )

        return [dict(row) for row in cursor.fetchall()]
    finally:
        connection.close()


def _execute(sql: str, params: tuple | None = None) -> int:
    """Run one write statement on PostgreSQL and return the row count."""

    connection = _live_connection()

    try:
        with connection:
            cursor = (
                execute_sql(connection, sql)
                if params is None
                else execute_sql(connection, sql, params)
            )
            rowcount = cursor.rowcount
    finally:
        connection.close()

    return rowcount


@pytest.fixture
def live_scope(live_postgres):
    """Yield unique test identifiers, then remove only this test's rows.

    The synthetic client address is taken from the TEST-NET-3 documentation
    range so login-attempt keys cannot collide with another test's buckets.
    Counters are intentionally left advanced: rewinding them would reset state
    that the application allocates monotonically.
    """

    marker = uuid.uuid4().hex
    scope = SimpleNamespace(
        prefix=f"pytest-api-{marker}",
        ip=f"203.0.113.{int(marker[:3], 16) % 251 + 2}",
        port=40000 + int(marker[3:6], 16) % 20000,
        ghost_username=f"pytest-api-{marker}-ghost",
    )

    yield scope

    account_key = auth._attempt_key(
        "account",
        scope.ip,
        " ".join(scope.ghost_username.split()).casefold(),
    )
    ip_key = auth._attempt_key("ip", scope.ip)
    prefix_pattern = f"{scope.prefix}%"

    connection = _live_connection()

    try:
        with connection:
            execute_sql(
                connection,
                """
                DELETE FROM comments
                WHERE card_id IN (
                    SELECT id FROM cards WHERE title LIKE ?
                )
                """,
                (prefix_pattern,),
            )
            execute_sql(
                connection,
                "DELETE FROM cards WHERE title LIKE ?",
                (prefix_pattern,),
            )
            execute_sql(
                connection,
                """
                DELETE FROM sessions
                WHERE user_id IN (
                    SELECT id FROM users WHERE username LIKE ?
                )
                """,
                (prefix_pattern,),
            )
            execute_sql(
                connection,
                """
                DELETE FROM ai_usage
                WHERE user_id IN (
                    SELECT id FROM users WHERE username LIKE ?
                )
                """,
                (prefix_pattern,),
            )
            execute_sql(
                connection,
                "DELETE FROM users WHERE username LIKE ?",
                (prefix_pattern,),
            )
            # Only the two keys this test's synthetic address can produce.
            execute_sql(
                connection,
                "DELETE FROM login_attempts WHERE attempt_key = ?",
                (account_key,),
            )
            execute_sql(
                connection,
                "DELETE FROM login_attempts WHERE attempt_key = ?",
                (ip_key,),
            )
    finally:
        connection.close()


@pytest.fixture
def live_accounts(live_scope, test_password_hash):
    """Create one admin and one member in PostgreSQL for the current test."""

    admin_username = f"{live_scope.prefix}-admin"
    member_username = f"{live_scope.prefix}-member"

    return SimpleNamespace(
        prefix=live_scope.prefix,
        scope=live_scope,
        ip=live_scope.ip,
        port=live_scope.port,
        password=TEST_PASSWORD,
        admin={
            "id": database.create_user(
                admin_username,
                test_password_hash,
                "admin",
                CREATED_AT,
            ),
            "username": admin_username,
            "role": "admin",
        },
        member={
            "id": database.create_user(
                member_username,
                test_password_hash,
                "member",
                CREATED_AT,
            ),
            "username": member_username,
            "role": "member",
        },
    )


def make_client(ip: str, port: int) -> TestClient:
    """A TestClient with a controlled ASGI peer address."""

    return TestClient(main_module.app, client=(ip, port))


@pytest.fixture
def live_client(live_accounts):
    """A started TestClient: the real lifespan runs against PostgreSQL."""

    with make_client(live_accounts.ip, live_accounts.port) as client:
        yield client


def authenticate(client: TestClient, account: dict) -> str:
    """Log in over HTTP and install the returned bearer token."""

    response = client.post(
        "/auth/login",
        json={"username": account["username"], "password": TEST_PASSWORD},
    )

    assert response.status_code == 200, response.status_code

    token = response.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"

    return token


def test_startup_lifespan_boots_and_hydrates_from_postgres(live_scope, monkeypatch):
    """Startup must use PostgreSQL: no SQLite DDL, cache loaded from the server.

    ``initialize_storage()`` runs ``database.initialize_database()``,
    ``ensure_bootstrap_admin()`` and the cache reload. On PostgreSQL the first
    step is a no-op (Alembic owns the schema), so a successful boot plus
    hydrated state proves the whole lifespan path on the real backend.
    """

    bootstrap_username = f"{live_scope.prefix}-bootstrap"
    monkeypatch.setenv("BOOTSTRAP_ADMIN_USERNAME", bootstrap_username)
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", TEST_PASSWORD)

    users_before = _fetch("SELECT COUNT(*) AS total FROM users")[0]["total"]
    # Bootstrap only runs on an empty user table, which is the documented
    # behaviour this suite must not change.
    users_after = users_before + 1 if users_before == 0 else users_before

    payload = card_payload(live_scope.prefix, "startup")
    card_id = database.create_card(payload)
    assert card_id not in app_state.cards

    with make_client(live_scope.ip, live_scope.port) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/").status_code == 200

        hydrated = app_state.cards.get(card_id)

        assert hydrated is not None
        assert hydrated.title == payload["title"]
        assert hydrated.status == "spec"
        # Counters come from the counters table, not from process memory.
        assert app_state.next_card_id == card_id + 1

        # Re-running the startup step must be idempotent for the admin account.
        main_module.initialize_storage()

        assert database.count_users() == users_after

    bootstrap = database.get_user_by_username(bootstrap_username)

    if users_before == 0:
        assert bootstrap is not None
        assert bootstrap["role"] == "admin"
        assert auth.verify_password(TEST_PASSWORD, bootstrap["password_hash"])
    else:
        # Users already exist, so startup must leave the account set alone.
        assert bootstrap is None


def test_login_session_validation_and_logout(live_accounts, live_client):
    """The auth routes must work end-to-end on PostgreSQL-backed sessions."""

    client = live_client

    unauthenticated = client.get("/cards")

    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["detail"] == "Not authenticated"

    response = client.post(
        "/auth/login",
        json={
            "username": live_accounts.admin["username"],
            "password": live_accounts.password,
        },
    )

    assert response.status_code == 200

    body = response.json()

    assert body["username"] == live_accounts.admin["username"]
    assert body["role"] == "admin"

    token = body["access_token"]

    stored = _fetch(
        "SELECT token_hash FROM sessions WHERE user_id = ?",
        (live_accounts.admin["id"],),
    )

    # Only the SHA-256 of the token is persisted in PostgreSQL.
    assert [row["token_hash"] for row in stored] == [auth.hash_token(token)]
    assert token not in "".join(row["token_hash"] for row in stored)

    client.headers["Authorization"] = f"Bearer {token}"

    assert client.get("/cards").status_code == 200

    created = client.post(
        "/cards",
        json={
            "title": f"{live_accounts.prefix}-session",
            "description": "Created with a validated PostgreSQL session.",
        },
    )

    assert created.status_code == 201

    forged = client.get(
        "/cards",
        headers={"Authorization": "Bearer not-a-real-token-value"},
    )

    assert forged.status_code == 401
    assert forged.json()["detail"] == "Invalid or expired token"

    assert client.post("/auth/logout").status_code == 204
    assert _fetch(
        "SELECT token_hash FROM sessions WHERE user_id = ?",
        (live_accounts.admin["id"],),
    ) == []
    assert client.get("/cards").status_code == 401


def test_card_crud_and_status_transitions_persist_in_postgres(
    live_accounts,
    live_client,
):
    """Card CRUD and workflow rules must survive a real application restart."""

    client = live_client
    token = authenticate(client, live_accounts.admin)

    title = f"{live_accounts.prefix}-card"

    created = client.post(
        "/cards",
        json={
            "title": title,
            "description": "Live PostgreSQL card",
            "assignee": "Live Tester",
        },
    )

    assert created.status_code == 201

    card = created.json()
    card_id = card["id"]

    assert isinstance(card_id, int)
    assert not isinstance(card_id, bool)
    assert card == {
        "id": card_id,
        "title": title,
        "description": "Live PostgreSQL card",
        "status": "spec",
        "assignee": "Live Tester",
    }
    assert client.get(f"/cards/{card_id}").json() == card
    assert card in client.get("/cards").json()

    missing_id = card_id + 10_000

    assert client.get(f"/cards/{missing_id}").status_code == 404
    assert client.patch(
        f"/cards/{missing_id}", json={"title": "ghost"}
    ).status_code == 404

    illegal = client.patch(f"/cards/{card_id}", json={"status": "done"})

    assert illegal.status_code == 409
    assert illegal.json()["detail"] == "Illegal card status transition"

    for status in ("ready", "in_progress", "review", "done"):
        transitioned = client.patch(f"/cards/{card_id}", json={"status": status})

        assert transitioned.status_code == 200, status
        assert transitioned.json()["status"] == status

    assert client.patch(f"/cards/{card_id}", json={"title": None}).status_code == 422
    assert client.patch(
        f"/cards/{card_id}", json={"assignee": "   "}
    ).status_code == 422

    # The update must be visible in PostgreSQL itself, not only in the cache.
    assert _fetch(
        "SELECT title, status, assignee FROM cards WHERE id = ?",
        (card_id,),
    ) == [{"title": title, "status": "done", "assignee": "Live Tester"}]

    # A fresh application instance reloads the card from PostgreSQL.
    app_state.cards.clear()

    with make_client(live_accounts.ip, live_accounts.port + 1) as restarted:
        restarted.headers["Authorization"] = f"Bearer {token}"

        assert restarted.get(f"/cards/{card_id}").json()["status"] == "done"

    member_token = auth.issue_token(live_accounts.member["id"])
    member_client = make_client(live_accounts.ip, live_accounts.port + 2)
    member_client.headers["Authorization"] = f"Bearer {member_token}"

    forbidden = member_client.delete(f"/cards/{card_id}")

    assert forbidden.status_code == 403
    assert forbidden.json()["detail"] == "Admin privileges required"

    assert client.delete(f"/cards/{card_id}").status_code == 204
    assert client.get(f"/cards/{card_id}").status_code == 404
    assert _fetch("SELECT id FROM cards WHERE id = ?", (card_id,)) == []
    assert client.delete(f"/cards/{card_id}").status_code == 404


def test_comment_authorship_and_cascade_deletion_over_http(
    live_accounts,
    live_client,
):
    """Comment routes must store author from the session and cascade deletes."""

    client = live_client

    client.headers["Authorization"] = f"Bearer {auth.issue_token(live_accounts.member['id'])}"

    card_id = client.post(
        "/cards",
        json={
            "title": f"{live_accounts.prefix}-commented",
            "description": "Host card for live PostgreSQL comments",
        },
    ).json()["id"]

    text = f"{live_accounts.prefix}: please add input validation."

    created = client.post(
        f"/cards/{card_id}/comments",
        json={"author": "Somebody Else", "text": text},
    )

    assert created.status_code == 201

    comment = created.json()

    # The submitted author is ignored: the session user owns the comment.
    assert comment["author"] == live_accounts.member["username"]
    assert comment["card_id"] == card_id
    assert comment["text"] == text

    assert [item["id"] for item in client.get(f"/cards/{card_id}/comments").json()] == [
        comment["id"]
    ]

    assert _fetch(
        "SELECT id, card_id, author, text FROM comments WHERE id = ?",
        (comment["id"],),
    ) == [
        {
            "id": comment["id"],
            "card_id": card_id,
            "author": live_accounts.member["username"],
            "text": text,
        }
    ]

    assert client.post(
        f"/cards/{card_id}/comments", json={"text": ""}
    ).status_code == 422
    assert client.post(
        f"/cards/{card_id + 10_000}/comments", json={"text": "orphan"}
    ).status_code == 404

    admin_client = make_client(live_accounts.ip, live_accounts.port + 1)
    admin_client.headers["Authorization"] = f"Bearer {auth.issue_token(live_accounts.admin['id'])}"

    assert admin_client.delete(f"/cards/{card_id}").status_code == 204

    # Deleting through the API removes the comment row from PostgreSQL too.
    assert _fetch(
        "SELECT id FROM comments WHERE id = ?",
        (comment["id"],),
    ) == []
    assert client.get(f"/cards/{card_id}/comments").status_code == 404
    assert client.get(f"/cards/{card_id}").status_code == 404


def test_comment_for_a_database_deleted_card_is_404_not_500(
    live_accounts,
    live_client,
):
    """Batch D3 over HTTP on PostgreSQL: a stale cache cannot force an FK 500.

    The comment route used to trust the per-process ``cards`` cache. Here the
    card row is removed directly in PostgreSQL while this process still caches
    it, so a comment must resolve through the durable row to the existing 404
    contract rather than inserting against a gone parent and tripping the
    foreign key.
    """

    client = live_client
    client.headers["Authorization"] = (
        f"Bearer {auth.issue_token(live_accounts.admin['id'])}"
    )

    card_id = client.post(
        "/cards",
        json={
            "title": f"{live_accounts.prefix}-stale-comment",
            "description": "Deleted in PostgreSQL but cached here",
        },
    ).json()["id"]

    # Another worker removes the card directly, bypassing this process cache.
    _execute("DELETE FROM comments WHERE card_id = ?", (card_id,))
    _execute("DELETE FROM cards WHERE id = ?", (card_id,))
    assert card_id in app_state.cards  # the stale mirror the old check trusted

    response = client.post(
        f"/cards/{card_id}/comments",
        json={"text": f"{live_accounts.prefix}-late-note"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Card not found"}
    assert client.get(f"/cards/{card_id}/comments").status_code == 404
    assert _fetch("SELECT id FROM comments WHERE card_id = ?", (card_id,)) == []


def test_login_rate_limiting_is_recorded_in_postgres(live_accounts, live_client):
    """Failed logins must lock the account using the real login_attempts table."""

    client = live_client
    scope = live_accounts.scope
    payload = {"username": scope.ghost_username, "password": WRONG_PASSWORD}

    for attempt in range(auth.MAX_FAILED_LOGINS):
        response = client.post("/auth/login", json=payload)

        assert response.status_code == 401, attempt
        assert response.json()["detail"] == "Invalid username or password"

    blocked = client.post("/auth/login", json=payload)

    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    assert blocked.json()["detail"] == (
        "Too many failed login attempts. Try again later."
    )
    assert WRONG_PASSWORD not in blocked.text

    account = database.get_login_attempt(
        auth._attempt_key("account", scope.ip, scope.ghost_username)
    )

    assert account is not None
    assert account["failed_count"] == auth.MAX_FAILED_LOGINS
    assert account["locked_until"] is not None

    aggregate = database.get_login_attempt(auth._attempt_key("ip", scope.ip))

    assert aggregate is not None
    # The aggregate per-address limit is higher, so it is not locked yet.
    assert aggregate["failed_count"] == auth.MAX_FAILED_LOGINS
    assert aggregate["locked_until"] is None

    # A different username from the same address is unaffected.
    assert client.post(
        "/auth/login",
        json={
            "username": live_accounts.admin["username"],
            "password": live_accounts.password,
        },
    ).status_code == 200


def test_assistant_quota_is_enforced_without_a_provider(
    live_accounts,
    live_client,
    monkeypatch,
):
    """The AI quota gate must reject with 429 before any provider is called."""

    client = live_client
    member = live_accounts.member

    client.headers["Authorization"] = f"Bearer {auth.issue_token(member['id'])}"

    calls: list[str] = []

    def fake_answer(message, current_cards, username):
        calls.append(message)

        return "stubbed reply", None

    # Groq and every other external provider stay untouched: the route must
    # reject the request before reaching this function at all.
    monkeypatch.setattr(main_module, "answer_board_request", fake_answer)

    limit = main_module.ASSISTANT_RATE_LIMIT

    for index in range(limit):
        response = client.post(
            "/assistant/chat",
            json={"message": f"{live_accounts.prefix} question {index}"},
        )

        assert response.status_code == 200, index
        assert response.json() == {"reply": "stubbed reply"}

    rejected = client.post(
        "/assistant/chat",
        json={"message": f"{live_accounts.prefix} one too many"},
    )

    assert rejected.status_code == 429
    assert int(rejected.headers["retry-after"]) > 0
    assert len(calls) == limit

    rows = _fetch(
        "SELECT route, request_count FROM ai_usage WHERE user_id = ?",
        (member["id"],),
    )

    # The rejected request consumed nothing, and usage is tracked per user.
    assert rows == [{"route": "assistant_chat", "request_count": limit}]

    other_user = live_accounts.admin

    admin_client = make_client(live_accounts.ip, live_accounts.port + 1)
    admin_client.headers["Authorization"] = (
        f"Bearer {auth.issue_token(other_user['id'])}"
    )

    assert admin_client.post(
        "/assistant/chat",
        json={"message": f"{live_accounts.prefix} admin question"},
    ).status_code == 200
    assert len(calls) == limit + 1
