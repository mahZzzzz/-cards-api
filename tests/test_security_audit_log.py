import logging

import pytest

from fastapi.testclient import TestClient

from app import auth
import app.main as main_module


LOGGER_NAME = "cards.security"


@pytest.fixture
def security_caplog(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    return caplog


def security_events(caplog, event=None):
    records = [
        record.security
        for record in caplog.records
        if getattr(record, "security", None) is not None
    ]

    if event is not None:
        records = [payload for payload in records if payload["event"] == event]

    return records


def audit_events_as_deployed(caplog, event=None):
    """Collect audit records without changing the logger's level.

    Record identity is de-duplicated so a record that is handled both by the
    logger's own handler and by propagation cannot be counted twice.
    """

    events = []
    seen = set()

    for record in caplog.records:
        if id(record) in seen:
            continue
        seen.add(id(record))

        payload = getattr(record, "security", None)

        if payload is None:
            continue

        if event is not None and payload["event"] != event:
            continue

        events.append(payload)

    return events


def security_logger():
    return logging.getLogger(LOGGER_NAME)


def login_payload(seeded_users, role="admin", password=None):
    return {
        "username": seeded_users[role]["username"],
        "password": seeded_users["password"] if password is None else password,
    }


def test_failed_login_is_audited(seeded_users, security_caplog):
    client = TestClient(main_module.app)

    response = client.post(
        "/auth/login",
        json=login_payload(seeded_users, password="wrong-password"),
    )

    assert response.status_code == 401
    events = security_events(security_caplog, "auth.login.failed")

    assert len(events) == 1
    assert events[0]["outcome"] == "failure"
    assert events[0]["status"] == 401
    assert events[0]["route"] == "/auth/login"
    assert events[0]["method"] == "POST"
    assert events[0]["actor_id"] is None
    assert "wrong-password" not in security_caplog.text
    assert seeded_users["password"] not in security_caplog.text


def test_successful_login_is_audited_once(seeded_users, security_caplog):
    client = TestClient(main_module.app)

    response = client.post("/auth/login", json=login_payload(seeded_users))

    assert response.status_code == 200
    token = response.json()["access_token"]
    events = security_events(security_caplog, "auth.login.succeeded")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["status"] == 200
    assert events[0]["actor_id"] == seeded_users["admin"]["id"]
    assert token not in security_caplog.text
    assert auth.hash_token(token) not in security_caplog.text


def test_login_rate_limit_is_audited(seeded_users, security_caplog):
    client = TestClient(main_module.app)
    payload = login_payload(seeded_users, password="wrong-password")

    for _ in range(auth.MAX_FAILED_LOGINS):
        assert client.post("/auth/login", json=payload).status_code == 401

    response = client.post("/auth/login", json=payload)

    assert response.status_code == 429
    events = security_events(security_caplog, "auth.login.rate_limited")

    assert len(events) == 1
    assert events[0]["outcome"] == "failure"
    assert events[0]["status"] == 429
    assert "wrong-password" not in security_caplog.text


def test_invalid_token_401_is_audited(seeded_users, security_caplog):
    token = "not-a-real-token"
    client = TestClient(main_module.app)
    client.headers["Authorization"] = f"Bearer {token}"

    response = client.get("/cards")

    assert response.status_code == 401
    events = security_events(security_caplog, "auth.token.rejected")

    assert len(events) == 1
    assert events[0]["outcome"] == "failure"
    assert events[0]["status"] == 401
    assert events[0]["reason"] == "invalid_token"
    assert token not in security_caplog.text
    assert auth.hash_token(token) not in security_caplog.text


def test_authorization_denial_is_audited_once(
    seeded_users,
    admin_client,
    member_client,
    security_caplog,
):
    card_id = admin_client.post(
        "/cards",
        json={"title": "Admin-owned card"},
    ).json()["id"]

    response = member_client.delete(f"/cards/{card_id}")

    assert response.status_code == 403
    events = security_events(security_caplog, "authz.denied")

    assert len(events) == 1
    assert events[0]["outcome"] == "failure"
    assert events[0]["status"] == 403
    assert events[0]["actor_id"] == seeded_users["member"]["id"]
    assert events[0]["route"] == "/cards/{card_id}"
    assert events[0]["method"] == "DELETE"
    assert events[0]["required_role"] == "admin"
    assert security_events(security_caplog, "card.deleted") == []
    assert security_events(security_caplog, "auth.token.rejected") == []


def test_card_deletion_success_and_not_found_are_audited(
    seeded_users,
    admin_client,
    security_caplog,
):
    card_id = admin_client.post(
        "/cards",
        json={"title": "Deletable card"},
    ).json()["id"]

    assert admin_client.delete(f"/cards/{card_id}").status_code == 204
    deleted = security_events(security_caplog, "card.deleted")

    assert len(deleted) == 1
    assert deleted[0]["outcome"] == "success"
    assert deleted[0]["status"] == 204
    assert deleted[0]["actor_id"] == seeded_users["admin"]["id"]
    assert deleted[0]["card_id"] == card_id

    assert admin_client.delete(f"/cards/{card_id}").status_code == 404
    missing = security_events(security_caplog, "card.delete.not_found")

    assert len(missing) == 1
    assert missing[0]["outcome"] == "failure"
    assert missing[0]["status"] == 404
    assert missing[0]["card_id"] == card_id
    assert len(security_events(security_caplog, "card.deleted")) == 1


def test_logout_is_audited(
    seeded_users,
    member_client,
    security_caplog,
):
    assert member_client.post("/auth/logout").status_code == 204
    events = security_events(security_caplog, "auth.logout")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["status"] == 204
    assert events[0]["actor_id"] == seeded_users["member"]["id"]


def test_untrusted_username_is_sanitized_and_bounded(seeded_users, security_caplog):
    forged = "attacker\r\nlevel=critical event=forged"
    client = TestClient(main_module.app)

    response = client.post(
        "/auth/login",
        json={"username": forged * 2, "password": "wrong-password"},
    )

    assert response.status_code == 401
    events = security_events(security_caplog, "auth.login.failed")

    assert len(events) == 1
    assert len(events[0]["username"]) <= 64
    assert "\r" not in events[0]["username"]
    assert "\n" not in events[0]["username"]

    # Untrusted text stays a single data field; it can never forge a field.
    assert events[0]["event"] == "auth.login.failed"
    assert "level" not in events[0]
    assert "forged" not in events[0]

    for record in security_caplog.records:
        message = record.getMessage()
        assert "\n" not in message
        assert "\r" not in message
        assert '"level":' not in message
        assert '"event": "forged"' not in message


def test_audit_events_never_contain_secrets(
    seeded_users,
    security_caplog,
):
    client = TestClient(main_module.app)
    response = client.post("/auth/login", json=login_payload(seeded_users))
    token = response.json()["access_token"]
    stored_hash = auth.hash_password(seeded_users["password"])

    client.headers["Authorization"] = f"Bearer {token}"
    assert client.get("/cards").status_code == 200
    client.headers["Authorization"] = "Bearer forged-token-value"
    assert client.get("/cards").status_code == 401

    text = security_caplog.text

    assert security_events(security_caplog)
    assert seeded_users["password"] not in text
    assert token not in text
    assert auth.hash_token(token) not in text
    assert stored_hash not in text
    assert "forged-token-value" not in text


# The tests below intentionally do not call caplog.set_level or touch the
# logger level. They exercise the configuration that normal uvicorn startup
# must provide, so they fail while that configuration is missing.


def test_lifespan_configures_security_logger_at_info(seeded_users, caplog):
    with TestClient(main_module.app):
        logger = security_logger()

        assert logger.level == logging.INFO
        assert logger.isEnabledFor(logging.INFO)
        assert len(logger.handlers) == 1


def test_repeated_lifespan_startup_does_not_duplicate_handlers(
    seeded_users,
    caplog,
):
    with TestClient(main_module.app):
        pass

    with TestClient(main_module.app):
        logger = security_logger()

        assert logger.level == logging.INFO
        assert len(logger.handlers) == 1


def test_successful_login_is_audited_once_as_deployed(
    seeded_users,
    caplog,
):
    with TestClient(main_module.app) as client:
        response = client.post(
            "/auth/login",
            json=login_payload(seeded_users),
        )

    assert response.status_code == 200
    events = audit_events_as_deployed(caplog, "auth.login.succeeded")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["actor_id"] == seeded_users["admin"]["id"]
    assert response.json()["access_token"] not in caplog.text


def test_logout_is_audited_once_as_deployed(
    seeded_users,
    caplog,
):
    with TestClient(main_module.app) as client:
        login = client.post("/auth/login", json=login_payload(seeded_users))
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"

        assert client.post("/auth/logout").status_code == 204

    events = audit_events_as_deployed(caplog, "auth.logout")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["actor_id"] == seeded_users["admin"]["id"]


def test_admin_card_deletion_is_audited_once_as_deployed(
    seeded_users,
    admin_token,
    caplog,
):
    with TestClient(main_module.app) as client:
        client.headers["Authorization"] = f"Bearer {admin_token}"
        card_id = client.post(
            "/cards",
            json={"title": "Deletion audit card"},
        ).json()["id"]

        assert client.delete(f"/cards/{card_id}").status_code == 204

    events = audit_events_as_deployed(caplog, "card.deleted")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["card_id"] == card_id
    assert events[0]["actor_id"] == seeded_users["admin"]["id"]
