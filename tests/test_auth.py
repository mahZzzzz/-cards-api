import base64
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import assistant_service
import database
from app import auth
import app.main as main_module


def make_client(token=None):
    client = TestClient(main_module.app)

    if token is not None:
        client.headers["Authorization"] = f"Bearer {token}"

    return client


def clear_auth_rows():
    connection = database.get_connection()

    try:
        with connection:
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM login_attempts")
            connection.execute("DELETE FROM users")
    finally:
        connection.close()


PROTECTED_REQUESTS = [
    ("get", "/cards", {}),
    ("post", "/cards", {"json": {"title": "Protected card"}}),
    ("patch", "/cards/1", {"json": {"title": "Protected update"}}),
    ("delete", "/cards/1", {}),
    ("get", "/cards/1/comments", {}),
    (
        "post",
        "/cards/1/comments",
        {"json": {"author": "Sam", "text": "Protected comment"}},
    ),
    ("post", "/assistant/chat", {"json": {"message": "How many cards?"}}),
    ("get", "/auth/me", {}),
]


def test_public_endpoints_do_not_require_authentication():
    client = make_client()

    assert client.get("/").status_code == 200
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize("role", ["admin", "member"])
def test_login_returns_token_and_role(seeded_users, role):
    credentials = seeded_users[role]
    client = make_client()

    response = client.post(
        "/auth/login",
        json={
            "username": credentials["username"],
            "password": seeded_users["password"],
        },
    )

    assert response.status_code == 200

    body = response.json()
    assert body["access_token"]
    assert body["token_type"] == "bearer"
    assert body["username"] == credentials["username"]
    assert body["role"] == role

    # The issued token must authenticate a protected request.
    client.headers["Authorization"] = f"Bearer {body['access_token']}"
    assert client.get("/cards").status_code == 200


def test_login_rejects_wrong_password(seeded_users):
    response = make_client().post(
        "/auth/login",
        json={
            "username": seeded_users["admin"]["username"],
            "password": "wrong-password",
        },
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_login_rejects_unknown_user(seeded_users):
    response = make_client().post(
        "/auth/login",
        json={
            "username": "does-not-exist",
            "password": seeded_users["password"],
        },
    )

    assert response.status_code == 401


def test_login_rejects_missing_fields(seeded_users):
    client = make_client()

    assert client.post("/auth/login", json={"username": "only"}).status_code == 422
    assert client.post("/auth/login", json={"password": "only"}).status_code == 422


def test_login_rate_limit_returns_429_with_retry_after(seeded_users):
    client = make_client()
    payload = {
        "username": seeded_users["admin"]["username"],
        "password": "wrong-password",
    }

    for _ in range(auth.MAX_FAILED_LOGINS):
        assert client.post("/auth/login", json=payload).status_code == 401

    response = client.post("/auth/login", json=payload)

    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


def test_successful_login_resets_rate_limit(seeded_users):
    client = make_client()
    credentials = seeded_users["admin"]
    wrong = {"username": credentials["username"], "password": "wrong-password"}
    correct = {
        "username": credentials["username"],
        "password": seeded_users["password"],
    }

    for _ in range(auth.MAX_FAILED_LOGINS - 1):
        assert client.post("/auth/login", json=wrong).status_code == 401

    assert client.post("/auth/login", json=correct).status_code == 200

    for _ in range(auth.MAX_FAILED_LOGINS - 1):
        assert client.post("/auth/login", json=wrong).status_code == 401


def test_unknown_username_still_verifies_password(monkeypatch, seeded_users):
    calls = []
    verify_password = auth.verify_password

    def spy(password, stored_hash):
        calls.append(stored_hash)
        return verify_password(password, stored_hash)

    monkeypatch.setattr(auth, "verify_password", spy)

    response = make_client().post(
        "/auth/login",
        json={"username": "does-not-exist", "password": "wrong-password"},
    )

    assert response.status_code == 401
    assert calls == [auth.DUMMY_PASSWORD_HASH]


def test_logout_revokes_only_the_current_session(seeded_users):
    credentials = seeded_users["member"]
    payload = {
        "username": credentials["username"],
        "password": seeded_users["password"],
    }
    first = make_client()
    second = make_client()
    first_token = first.post("/auth/login", json=payload).json()["access_token"]
    second_token = second.post("/auth/login", json=payload).json()["access_token"]
    first.headers["Authorization"] = f"Bearer {first_token}"
    second.headers["Authorization"] = f"Bearer {second_token}"

    assert first.post("/auth/logout").status_code == 204

    assert first.get("/cards").status_code == 401
    assert second.get("/cards").status_code == 200


def test_logout_requires_authentication(seeded_users):
    assert make_client().post("/auth/logout").status_code == 401


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    PROTECTED_REQUESTS,
    ids=[f"{method.upper()} {path}" for method, path, _ in PROTECTED_REQUESTS],
)
def test_missing_token_returns_401(seeded_users, method, path, kwargs):
    response = getattr(make_client(), method)(path, **kwargs)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_prd_preview_requires_authentication(seeded_users):
    response = make_client().post(
        "/prd/preview",
        files={"file": ("prd.pdf", b"%PDF-1.4", "application/pdf")},
    )

    assert response.status_code == 401


def test_invalid_token_returns_401(seeded_users):
    response = make_client("not-a-real-token").get("/cards")

    assert response.status_code == 401


def test_malformed_authorization_scheme_returns_401(seeded_users):
    client = make_client()
    client.headers["Authorization"] = "Basic abc123"

    assert client.get("/cards").status_code == 401


def test_expired_token_returns_401_and_is_removed(seeded_users):
    token = auth.issue_token(
        seeded_users["member"]["id"],
        ttl_seconds=-60,
    )

    response = make_client(token).get("/cards")

    assert response.status_code == 401

    connection = database.get_connection()
    try:
        stored = connection.execute(
            "SELECT COUNT(*) FROM sessions WHERE token_hash = ?",
            (auth.hash_token(token),),
        ).fetchone()[0]
    finally:
        connection.close()

    assert stored == 0


def test_member_can_manage_cards_and_comments(seeded_users, member_client):
    created = member_client.post(
        "/cards",
        json={"title": "Member card", "description": "Allowed"},
    )

    assert created.status_code == 201
    card_id = created.json()["id"]

    updated = member_client.patch(
        f"/cards/{card_id}",
        json={"status": "ready"},
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "ready"

    comment = member_client.post(
        f"/cards/{card_id}/comments",
        json={"author": "Sam", "text": "Member comment"},
    )
    assert comment.status_code == 201
    assert comment.json()["author"] == seeded_users["member"]["username"]

    assert member_client.get("/cards").status_code == 200
    assert member_client.get(f"/cards/{card_id}").status_code == 200
    assert member_client.get(f"/cards/{card_id}/comments").status_code == 200


def test_comment_author_cannot_be_spoofed_by_member(
    seeded_users,
    member_client,
):
    card_id = member_client.post(
        "/cards",
        json={"title": "Member author spoofing"},
    ).json()["id"]

    comment = member_client.post(
        f"/cards/{card_id}/comments",
        json={"author": "test-admin", "text": "Spoofed comment"},
    )

    assert comment.status_code == 201
    assert comment.json()["author"] == seeded_users["member"]["username"]


def test_member_cannot_delete_card(admin_client, member_client):
    card_id = admin_client.post(
        "/cards",
        json={"title": "Admin-owned card"},
    ).json()["id"]

    response = member_client.delete(f"/cards/{card_id}")

    assert response.status_code == 403
    assert response.json()["detail"] == "Admin privileges required"

    # The card must still exist and be readable.
    assert admin_client.get(f"/cards/{card_id}").status_code == 200


def test_admin_can_delete_card(admin_client):
    card_id = admin_client.post(
        "/cards",
        json={"title": "Deletable card"},
    ).json()["id"]

    assert admin_client.delete(f"/cards/{card_id}").status_code == 204


def test_invalid_token_takes_precedence_over_role_check(seeded_users):
    response = make_client("invalid-token").delete("/cards/1")

    assert response.status_code == 401


def test_member_can_use_assistant(monkeypatch, member_client):
    def fake_chat_completion(messages, **kwargs):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="The board is available.",
                        tool_calls=[],
                    )
                )
            ]
        )

    monkeypatch.setattr(
        assistant_service,
        "chat_completion",
        fake_chat_completion,
    )

    response = member_client.post(
        "/assistant/chat",
        json={"message": "Is the board available?"},
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "The board is available."


def test_password_hash_is_salted_and_verifiable():
    first = auth.hash_password("correct horse")
    second = auth.hash_password("correct horse")

    assert first.startswith("scrypt$")
    assert first != second
    assert "correct horse" not in first
    assert auth.verify_password("correct horse", first)
    assert not auth.verify_password("wrong", first)
    assert not auth.verify_password("correct horse", "not-a-hash")


def test_login_stores_only_token_hash(seeded_users):
    token = make_client().post(
        "/auth/login",
        json={
            "username": seeded_users["admin"]["username"],
            "password": seeded_users["password"],
        },
    ).json()["access_token"]

    connection = database.get_connection()
    try:
        stored_hashes = [
            row["token_hash"]
            for row in connection.execute(
                "SELECT token_hash FROM sessions"
            ).fetchall()
        ]
    finally:
        connection.close()

    assert token not in stored_hashes
    assert auth.hash_token(token) in stored_hashes


def test_bootstrap_fails_without_credentials(monkeypatch):
    clear_auth_rows()
    monkeypatch.delenv("BOOTSTRAP_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("BOOTSTRAP_ADMIN_PASSWORD", raising=False)

    with pytest.raises(RuntimeError, match="bootstrap credentials"):
        auth.ensure_bootstrap_admin()

    assert database.count_users() == 0


def test_application_startup_fails_without_bootstrap_credentials(
    monkeypatch,
):
    clear_auth_rows()
    monkeypatch.delenv("BOOTSTRAP_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("BOOTSTRAP_ADMIN_PASSWORD", raising=False)

    with pytest.raises(RuntimeError, match="bootstrap credentials"):
        with TestClient(main_module.app):
            pass


def test_bootstrap_creates_admin_from_environment(monkeypatch):
    clear_auth_rows()
    monkeypatch.setenv("BOOTSTRAP_ADMIN_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-password")

    auth.ensure_bootstrap_admin()

    user = database.get_user_by_username("bootstrap-admin")

    assert user is not None
    assert user["role"] == "admin"
    assert auth.verify_password(
        "bootstrap-password",
        user["password_hash"],
    )

    # Running again must not create a second bootstrap user.
    auth.ensure_bootstrap_admin()
    assert database.count_users() == 1


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def make_legacy_hash(password: str, n: int = 2 ** 14) -> str:
    """Build a hash in the pre-M-8 format (N=2**14)."""

    salt = b"0123456789abcdef"
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=8,
        p=1,
        dklen=32,
        maxmem=64 * 1024 * 1024,
    )
    return f"scrypt${n}$8$1${_encode(salt)}${_encode(derived)}"


def _stored_hash(username: str) -> str:
    connection = database.get_connection()
    try:
        return connection.execute(
            "SELECT password_hash FROM users WHERE username = ?",
            (username,),
        ).fetchone()["password_hash"]
    finally:
        connection.close()


def test_legacy_hash_still_verifies():
    legacy = make_legacy_hash("legacy-password")

    assert legacy.startswith("scrypt$16384$")
    assert auth.verify_password("legacy-password", legacy)
    assert not auth.verify_password("wrong-password", legacy)


def test_new_hashes_use_hardened_parameters():
    stored = auth.hash_password("new-password")
    algorithm, n_text, r_text, p_text, _, _ = stored.split("$")

    assert algorithm == "scrypt"
    assert int(n_text) == 2 ** 17
    assert auth.SCRYPT_N == 2 ** 17
    assert (int(r_text), int(p_text)) == (8, 1)
    assert auth.verify_password("new-password", stored)
    assert not auth.verify_password("wrong-password", stored)


def test_dummy_hash_matches_hardened_parameters():
    assert auth.DUMMY_PASSWORD_HASH.startswith("scrypt$131072$")
    assert not auth.verify_password("", auth.DUMMY_PASSWORD_HASH)
    assert not auth.verify_password(
        "anything", auth.DUMMY_PASSWORD_HASH
    )


@pytest.mark.parametrize(
    "stored_hash",
    [
        "",
        "not-a-hash",
        "bcrypt$16384$8$1$c2FsdA==$aGFzaA==",
        "scrypt$16384$8$1$c2FsdA==",
        "scrypt$abc$8$1$c2FsdA==$aGFzaA==",
        "scrypt$3$8$1$c2FsdA==$aGFzaA==",
        "scrypt$16384$0$1$c2FsdA==$aGFzaA==",
        "scrypt$16384$8$0$c2FsdA==$aGFzaA==",
        "scrypt$2097152$8$1$c2FsdA==$aGFzaA==",
        "scrypt$131072$8$1$!!!$aGFzaA==",
    ],
)
def test_malformed_hashes_are_rejected(stored_hash):
    assert auth.verify_password("password", stored_hash) is False


def test_successful_login_upgrades_legacy_hash(seeded_users):
    username = seeded_users["member"]["username"]
    legacy = make_legacy_hash(seeded_users["password"])
    connection = database.get_connection()
    try:
        with connection:
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE username = ?",
                (legacy, username),
            )
    finally:
        connection.close()

    response = make_client().post(
        "/auth/login",
        json={
            "username": username,
            "password": seeded_users["password"],
        },
    )

    assert response.status_code == 200
    upgraded = _stored_hash(username)
    assert upgraded != legacy
    assert upgraded.startswith("scrypt$131072$")
    assert auth.verify_password(seeded_users["password"], upgraded)


def test_failed_login_does_not_rehash(seeded_users):
    username = seeded_users["admin"]["username"]
    legacy = make_legacy_hash(seeded_users["password"])
    connection = database.get_connection()
    try:
        with connection:
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE username = ?",
                (legacy, username),
            )
    finally:
        connection.close()

    response = make_client().post(
        "/auth/login",
        json={"username": username, "password": "wrong-password"},
    )

    assert response.status_code == 401
    assert _stored_hash(username) == legacy


def test_login_does_not_downgrade_stronger_hash(seeded_users):
    username = seeded_users["admin"]["username"]
    before = _stored_hash(username)
    assert before.startswith("scrypt$131072$")

    response = make_client().post(
        "/auth/login",
        json={
            "username": username,
            "password": seeded_users["password"],
        },
    )

    assert response.status_code == 200
    assert _stored_hash(username) == before


# ---------------------------------------------------------------------------
# Instructor finding N-3: aggregate per-IP failed-login limit and
# BOOTSTRAP_ADMIN_PASSWORD strength. These tests pin the agreed behaviour:
# 20 failures per client IP across all usernames in a 15-minute window,
# layered on top of the existing 5-per-(IP, username) limit.
# ---------------------------------------------------------------------------

N3_MAX_FAILED_LOGINS_PER_IP = 20
N3_MIN_BOOTSTRAP_PASSWORD_LENGTH = 15
WRONG_PASSWORD = "wrong-password-never-valid"
TEST_CLIENT_IP = "198.51.100.9"


def make_ip_client(client_ip=TEST_CLIENT_IP, port=41000):
    """TestClient whose ASGI peer address is fully controlled."""

    return TestClient(main_module.app, client=(client_ip, port))


@pytest.fixture
def stub_password_check(seeded_users, monkeypatch):
    """Replace scrypt with a pure comparison so failures stay cheap.

    Login semantics are preserved: only the seeded password verifies. The
    rate-limiting logic under test does not depend on the KDF.
    """

    expected = seeded_users["password"]
    monkeypatch.setattr(
        auth,
        "verify_password",
        lambda password, stored_hash: password == expected,
    )


@pytest.fixture
def frozen_clock(monkeypatch):
    """Advanceable UTC clock for auth; no test ever sleeps."""

    state = {"now": datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(auth, "_utcnow", lambda: state["now"])

    def advance(seconds: int) -> datetime:
        state["now"] = state["now"] + timedelta(seconds=seconds)
        return state["now"]

    return SimpleNamespace(advance=advance)


@pytest.fixture
def audit_log(caplog):
    caplog.set_level(logging.INFO, logger="cards.security")
    return caplog


def audit_events(caplog, event=None):
    """Deduplicated audit payloads captured by caplog."""

    payloads = {}

    for record in caplog.records:
        payload = getattr(record, "security", None)
        if payload is None:
            continue
        if event is not None and payload["event"] != event:
            continue
        payloads[id(record)] = payload

    return list(payloads.values())


def spray_usernames(count: int) -> list[str]:
    # Distinct names, so no (IP, username) key ever reaches five failures.
    return [f"spray-user-{index:03d}" for index in range(count)]


def test_n3_rotating_usernames_trigger_aggregate_ip_lockout(
    seeded_users,
    stub_password_check,
):
    client = make_ip_client()

    # Two-sided bound: fewer than 20 failures must not block, so a fix that
    # counts the 20th attempt as blocked (or picks a tighter cap) also fails.
    for username in spray_usernames(N3_MAX_FAILED_LOGINS_PER_IP - 1):
        response = client.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
        )
        assert response.status_code == 401, username

    assert client.post(
        "/auth/login",
        json={
            "username": spray_usernames(N3_MAX_FAILED_LOGINS_PER_IP)[-1],
            "password": WRONG_PASSWORD,
        },
    ).status_code == 401

    blocked = client.post(
        "/auth/login",
        json={"username": "spray-user-999", "password": WRONG_PASSWORD},
    )

    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    assert blocked.json()["detail"] == (
        "Too many failed login attempts. Try again later."
    )
    assert WRONG_PASSWORD not in json.dumps(blocked.json())


def test_n3_other_client_ip_is_not_locked_out(seeded_users, stub_password_check):
    attacker = make_ip_client(TEST_CLIENT_IP)

    for username in spray_usernames(N3_MAX_FAILED_LOGINS_PER_IP):
        attacker.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
        )

    assert attacker.post(
        "/auth/login",
        json={"username": "spray-user-999", "password": WRONG_PASSWORD},
    ).status_code == 429

    bystander = make_ip_client("198.51.100.10", 41001)

    # Same usernames, different peer address: only normal 401s.
    for username in spray_usernames(3):
        assert bystander.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
        ).status_code == 401

    valid = bystander.post(
        "/auth/login",
        json={
            "username": seeded_users["admin"]["username"],
            "password": seeded_users["password"],
        },
    )

    assert valid.status_code == 200
    assert valid.json()["access_token"]


def test_n3_aggregate_lockout_expires_after_window(
    seeded_users,
    stub_password_check,
    frozen_clock,
):
    client = make_ip_client()

    for username in spray_usernames(N3_MAX_FAILED_LOGINS_PER_IP):
        client.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
        )

    assert client.post(
        "/auth/login",
        json={"username": "spray-user-999", "password": WRONG_PASSWORD},
    ).status_code == 429

    frozen_clock.advance(auth.LOGIN_WINDOW_SECONDS + 1)

    # Expiry must reset the window, not permanently ban the address.
    assert client.post(
        "/auth/login",
        json={"username": "spray-user-999", "password": WRONG_PASSWORD},
    ).status_code == 401

    for username in spray_usernames(N3_MAX_FAILED_LOGINS_PER_IP)[1:]:
        assert client.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
        ).status_code == 401

    assert client.post(
        "/auth/login",
        json={"username": "spray-user-777", "password": WRONG_PASSWORD},
    ).status_code == 429


def test_n3_per_ip_username_limit_and_success_unchanged(
    seeded_users,
    stub_password_check,
):
    client = make_ip_client()
    username = seeded_users["member"]["username"]

    # A successful login still resets the (IP, username) budget.
    for _ in range(auth.MAX_FAILED_LOGINS - 1):
        assert client.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
        ).status_code == 401

    success = client.post(
        "/auth/login",
        json={"username": username, "password": seeded_users["password"]},
    )
    assert success.status_code == 200
    assert success.json()["role"] == "member"

    # The per-(IP, username) limit still trips at exactly five failures,
    # with only nine aggregate IP failures recorded (4 + 5), well below 20.
    for _ in range(auth.MAX_FAILED_LOGINS):
        assert client.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
        ).status_code == 401

    blocked = client.post(
        "/auth/login",
        json={"username": username, "password": WRONG_PASSWORD},
    )

    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_n3_bootstrap_rejects_short_password_without_creating_user(monkeypatch):
    clear_auth_rows()
    short_password = "Only-Fourteen!"  # 14 characters
    assert len(short_password) == N3_MIN_BOOTSTRAP_PASSWORD_LENGTH - 1

    monkeypatch.setenv("BOOTSTRAP_ADMIN_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", short_password)

    with pytest.raises(RuntimeError) as error:
        auth.ensure_bootstrap_admin()

    message = str(error.value)

    assert "BOOTSTRAP_ADMIN_PASSWORD" in message
    assert str(N3_MIN_BOOTSTRAP_PASSWORD_LENGTH) in message
    assert short_password not in message
    assert database.count_users() == 0
    assert database.get_user_by_username("bootstrap-admin") is None


def test_n3_application_startup_fails_on_short_bootstrap_password(monkeypatch):
    clear_auth_rows()
    monkeypatch.setenv("BOOTSTRAP_ADMIN_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "short-admin-pw")

    with pytest.raises(RuntimeError, match="BOOTSTRAP_ADMIN_PASSWORD"):
        with TestClient(main_module.app):
            pass

    assert database.count_users() == 0


def test_n3_bootstrap_accepts_minimum_length_password(monkeypatch):
    clear_auth_rows()
    password = "correct-horse-1"  # exactly the agreed minimum
    assert len(password) == N3_MIN_BOOTSTRAP_PASSWORD_LENGTH

    monkeypatch.setenv("BOOTSTRAP_ADMIN_USERNAME", "bootstrap-admin")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", password)

    auth.ensure_bootstrap_admin()

    created = database.get_user_by_username("bootstrap-admin")
    assert created is not None
    assert created["role"] == "admin"
    assert password not in created["password_hash"]


def test_n3_forwarded_headers_cannot_bypass_ip_lockout(
    seeded_users,
    stub_password_check,
    audit_log,
):
    client = make_ip_client()

    for index, username in enumerate(
        spray_usernames(N3_MAX_FAILED_LOGINS_PER_IP)
    ):
        response = client.post(
            "/auth/login",
            json={"username": username, "password": WRONG_PASSWORD},
            headers={"X-Forwarded-For": f"203.0.113.{index}"},
        )
        assert response.status_code == 401, username

    blocked = client.post(
        "/auth/login",
        json={"username": "spray-user-999", "password": WRONG_PASSWORD},
        headers={
            "X-Forwarded-For": "203.0.113.200, 198.51.100.1",
            "X-Real-IP": "203.0.113.200",
        },
    )

    assert blocked.status_code == 429

    # The peer address, not attacker-supplied headers, drives the limit and
    # the audit trail.
    for payload in audit_events(audit_log, "auth.login.rate_limited"):
        assert payload["client"] == TEST_CLIENT_IP
    assert "203.0.113.200" not in audit_log.text


def test_n3_login_never_leaks_secrets(seeded_users, audit_log):
    client = make_ip_client()
    password = seeded_users["password"]

    rejected = client.post(
        "/auth/login",
        json={"username": "spray-user-001", "password": password},
    )
    assert rejected.status_code == 401

    issued = client.post(
        "/auth/login",
        json={
            "username": seeded_users["admin"]["username"],
            "password": password,
        },
    )
    assert issued.status_code == 200
    token = issued.json()["access_token"]

    assert password not in json.dumps(rejected.json())
    assert password not in json.dumps(issued.json())
    assert auth.hash_token(token) not in json.dumps(issued.json())
    assert audit_events(audit_log)
    assert password not in audit_log.text
    assert token not in audit_log.text
