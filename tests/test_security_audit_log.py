import logging

import pytest

from fastapi.testclient import TestClient

from app import auth
from app.cards import repository as card_repository
from app.cards import service as card_service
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


# ---------------------------------------------------------------------------
# M-13 Build C: card mutation audit logging.
#
# Card creation, editing, status transitions and comment creation must each
# produce exactly one success audit event carrying the authenticated actor
# ID, the action type and the relevant card ID. Card titles, descriptions,
# assignees, comment text and usernames never reach the audit log, and no
# request may be double-audited (a failure stays covered only by the
# request-boundary handler, and a transition is one event, not an update
# plus a separate move record).
# ---------------------------------------------------------------------------


def test_card_creation_is_audited_once(
    seeded_users,
    member_client,
    security_caplog,
):
    title = "Audit-Only Title Xq7m"
    description = "Audit-Only Description Kv2w"
    assignee = "Audit-Only Assignee Zt9r"

    response = member_client.post(
        "/cards",
        json={
            "title": title,
            "description": description,
            "assignee": assignee,
        },
    )

    assert response.status_code == 201
    events = security_events(security_caplog, "card.created")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["status"] == 201
    assert events[0]["actor_id"] == seeded_users["member"]["id"]
    assert events[0]["card_id"] == response.json()["id"]
    assert events[0]["route"] == "/cards"
    assert events[0]["method"] == "POST"

    # The creation is one event; no other mutation event fires.
    assert security_events(security_caplog, "card.updated") == []
    assert security_events(security_caplog, "comment.created") == []

    # Card content is never an audit field.
    text = security_caplog.text

    assert title not in text
    assert description not in text
    assert assignee not in text


def test_card_update_is_audited_once_without_content(
    seeded_users,
    member_client,
    security_caplog,
):
    card_id = member_client.post(
        "/cards",
        json={"title": "Audit base card"},
    ).json()["id"]

    new_title = "Audit-Only Renamed Title Jm4c"
    new_description = "Audit-Only Renamed Description Wh8d"

    response = member_client.patch(
        f"/cards/{card_id}",
        json={"title": new_title, "description": new_description},
    )

    assert response.status_code == 200
    events = security_events(security_caplog, "card.updated")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["status"] == 200
    assert events[0]["actor_id"] == seeded_users["member"]["id"]
    assert events[0]["card_id"] == card_id
    assert events[0]["route"] == "/cards/{card_id}"
    assert events[0]["method"] == "PATCH"
    assert events[0]["status_changed"] is False
    assert events[0]["fields_changed"] == "description,title"
    assert "from_status" not in events[0]
    assert "to_status" not in events[0]

    # The edit does not re-audit the original creation.
    assert len(security_events(security_caplog, "card.created")) == 1

    text = security_caplog.text

    assert new_title not in text
    assert new_description not in text


def test_card_status_transition_is_audited_within_one_event(
    member_client,
    security_caplog,
):
    card_id = member_client.post(
        "/cards",
        json={"title": "Transition audit card"},
    ).json()["id"]

    response = member_client.patch(
        f"/cards/{card_id}",
        json={"status": "ready"},
    )

    assert response.status_code == 200
    events = security_events(security_caplog, "card.updated")

    # A move is one mutation: exactly one event, not an update plus a
    # separate transition record.
    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["card_id"] == card_id
    assert events[0]["status_changed"] is True
    assert events[0]["from_status"] == "spec"
    assert events[0]["to_status"] == "ready"
    assert events[0]["fields_changed"] == "status"
    assert len(security_events(security_caplog, "card.created")) == 1


def test_failed_card_updates_are_not_audited_as_mutations(
    member_client,
    security_caplog,
):
    card_id = member_client.post(
        "/cards",
        json={"title": "Failure gate card"},
    ).json()["id"]

    assert member_client.patch(
        f"/cards/{card_id}",
        json={"status": "done"},
    ).status_code == 409
    assert member_client.patch(
        "/cards/999999",
        json={"title": "Ghost edit"},
    ).status_code == 404
    assert member_client.patch(
        "/cards/999999",
        json={"status": "ready"},
    ).status_code == 404
    assert member_client.patch(
        f"/cards/{card_id}",
        json={"title": None},
    ).status_code == 422

    assert security_events(security_caplog, "card.updated") == []
    assert security_events(security_caplog, "card.deleted") == []

    # Only the creation was audited; handled failures never reach the
    # request-boundary event either.
    assert len(security_events(security_caplog, "card.created")) == 1
    assert security_events(security_caplog, "request.unhandled_error") == []


def test_comment_creation_is_audited_once_without_text(
    seeded_users,
    member_client,
    security_caplog,
):
    card_id = member_client.post(
        "/cards",
        json={"title": "Comment audit host"},
    ).json()["id"]

    comment_text = "Audit-Only Comment Text Rb6n"

    response = member_client.post(
        f"/cards/{card_id}/comments",
        json={"text": comment_text},
    )

    assert response.status_code == 201
    events = security_events(security_caplog, "comment.created")

    assert len(events) == 1
    assert events[0]["outcome"] == "success"
    assert events[0]["status"] == 201
    assert events[0]["actor_id"] == seeded_users["member"]["id"]
    assert events[0]["card_id"] == card_id
    assert events[0]["comment_id"] == response.json()["id"]
    assert events[0]["route"] == "/cards/{card_id}/comments"
    assert events[0]["method"] == "POST"

    # The audit identifies the actor by ID only; the username and the
    # comment text never enter the log.
    text = security_caplog.text

    assert comment_text not in text
    assert seeded_users["member"]["username"] not in text


def test_comment_on_missing_card_is_not_audited(
    member_client,
    security_caplog,
):
    response = member_client.post(
        "/cards/987654/comments",
        json={"text": "Orphan audit comment"},
    )

    assert response.status_code == 404
    assert security_events(security_caplog, "comment.created") == []


def test_card_mutations_are_audited_once_as_deployed(
    seeded_users,
    caplog,
):
    with TestClient(main_module.app) as client:
        login = client.post(
            "/auth/login",
            json=login_payload(seeded_users, role="member"),
        )
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"

        card_id = client.post(
            "/cards",
            json={"title": "Deployed audit card"},
        ).json()["id"]

        assert client.patch(
            f"/cards/{card_id}",
            json={"title": "Deployed-Only Renamed Title Tz5b"},
        ).status_code == 200
        assert client.patch(
            f"/cards/{card_id}",
            json={"status": "ready"},
        ).status_code == 200
        comment = client.post(
            f"/cards/{card_id}/comments",
            json={"text": "Deployed-Only Comment Text Fw3q"},
        ).json()

    created = audit_events_as_deployed(caplog, "card.created")
    updated = audit_events_as_deployed(caplog, "card.updated")
    commented = audit_events_as_deployed(caplog, "comment.created")

    # One event per mutation; the move adds no second record.
    assert len(created) == 1
    assert len(updated) == 2
    assert len(commented) == 1

    assert created[0]["outcome"] == "success"
    assert created[0]["card_id"] == card_id
    assert created[0]["actor_id"] == seeded_users["member"]["id"]
    assert updated[0]["status_changed"] is False
    assert updated[0]["fields_changed"] == "title"
    assert updated[1]["status_changed"] is True
    assert updated[1]["from_status"] == "spec"
    assert updated[1]["to_status"] == "ready"
    assert commented[0]["comment_id"] == comment["id"]
    assert commented[0]["route"] == "/cards/{card_id}/comments"

    text = caplog.text

    assert token not in text
    assert seeded_users["password"] not in text
    assert "Deployed audit card" not in text
    assert "Deployed-Only Renamed Title Tz5b" not in text
    assert "Deployed-Only Comment Text Fw3q" not in text
    assert seeded_users["member"]["username"] not in text


# ---------------------------------------------------------------------------
# M-13 Build C follow-up: the ``card.updated`` transition metadata must
# describe the actually committed transition. A pre-update status read that
# happens outside the locked write transaction can go stale when an
# independent connection commits in between, which would either fabricate a
# move this actor never made or name a source state the card did not hold at
# commit time. The audit pre-image therefore has to come from the same
# transaction that writes the row.
# ---------------------------------------------------------------------------


def _let_another_worker_commit_first(monkeypatch, card_id, transform):
    """Commit ``transform`` on ``card_id`` through the repository (a second
    connection) just before this request's own service update runs."""

    original_update = card_service.update_card
    raced = []

    def racing_update(card_id_arg, update, **kwargs):
        if card_id_arg == card_id and card_id not in raced:
            raced.append(card_id)
            card_repository.update_card(card_id_arg, transform)
        return original_update(card_id_arg, update, **kwargs)

    monkeypatch.setattr(card_service, "update_card", racing_update)


def _other_worker_moves_to(row_status):
    def move(row):
        moved = dict(row)
        moved["status"] = row_status
        return moved

    return move


def test_card_update_audit_cannot_fabricate_a_concurrently_committed_move(
    member_client,
    security_caplog,
    monkeypatch,
):
    card_id = member_client.post(
        "/cards",
        json={"title": "Raced move card"},
    ).json()["id"]

    # Another connection commits spec -> ready after this request has seen
    # the card but before its update transaction runs. This request then
    # writes ``ready`` onto an already ``ready`` card: it performed no move,
    # so the audit must not attribute the other worker's transition to it.
    _let_another_worker_commit_first(monkeypatch, card_id, _other_worker_moves_to("ready"))

    response = member_client.patch(
        f"/cards/{card_id}",
        json={"status": "ready"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    events = security_events(security_caplog, "card.updated")

    assert len(events) == 1
    assert events[0]["status_changed"] is False
    assert "from_status" not in events[0]
    assert "to_status" not in events[0]
    assert events[0]["fields_changed"] == "status"


def test_card_update_audit_from_status_reflects_the_committed_pre_image(
    member_client,
    security_caplog,
    monkeypatch,
):
    card_id = member_client.post(
        "/cards",
        json={"title": "Raced source card"},
    ).json()["id"]

    # Another connection commits spec -> ready first, so this request's
    # legal move is ready -> in_progress. The audited source must be the
    # state the row actually held at commit time, never the stale state an
    # earlier read saw.
    _let_another_worker_commit_first(monkeypatch, card_id, _other_worker_moves_to("ready"))

    response = member_client.patch(
        f"/cards/{card_id}",
        json={"status": "in_progress"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"
    events = security_events(security_caplog, "card.updated")

    assert len(events) == 1
    assert events[0]["status_changed"] is True
    assert events[0]["from_status"] == "ready"
    assert events[0]["to_status"] == "in_progress"
