"""Batch D: agent authorization enforcement (written failing-first).

Instructor anchors (Mahshid Review Report, third review, 9 December 2026,
Feature 13 gap): "No agent accounts, so the plan's check ('an agent token
cannot move a card to Done') cannot apply. Any member can move any card to
done, including the person who did the work." Next steps: "Add agent
accounts (a role that cannot approve or move to `done`) ...". Internship
plan: "A human approves the spec" (Ready) and "the agent that builds a
card never validates it" (Done).

Batch D enforces exactly two role rules server-side, at the single
card-update transaction boundary:

    spec  -> ready   (approval)   agent: 403
    review -> done   (validation) agent: 403

Every other documented behavior is preserved: human roles keep N7-2
permissions, illegal transitions stay 409, missing cards stay 404, body
validation stays 422, missing tokens stay 401, no-op status writes stay
200 no-ops, and DELETE stays admin-only. No new human review restrictions
and no review -> in_progress rework path are introduced (unresolved
instructor decisions).

Denials are audited as exactly one ``authz.denied`` event (M-13
conventions: actor ID, safe enum metadata only, no card content), and a
denied request must emit no ``card.updated`` success event.

All tests run against the function-scoped isolated SQLite databases from
conftest. No real LLM call can occur: the autouse fixture blocks it.
"""

import json
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import assistant_service
import app.main as main_module


LOGGER_NAME = "cards.security"

AGENT_FORBIDDEN_DETAIL = (
    "Agents cannot approve specs or move cards to done"
)


@pytest.fixture(autouse=True)
def security_caplog(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    return caplog


@pytest.fixture(autouse=True)
def block_real_llm(monkeypatch):
    """No Batch D test may reach a real model."""

    def fail(*args, **kwargs):
        raise AssertionError("Real LLM call attempted during test")

    monkeypatch.setattr(assistant_service, "chat_completion", fail)


def security_events(caplog, event=None):
    records = [
        record.security
        for record in caplog.records
        if getattr(record, "security", None) is not None
    ]

    if event is not None:
        records = [p for p in records if p["event"] == event]

    return records


def make_card(admin_client, title="Batch D card"):
    response = admin_client.post("/cards", json={"title": title})
    assert response.status_code == 201
    return response.json()["id"]


def advance(admin_client, card_id, *statuses):
    for status in statuses:
        response = admin_client.patch(
            f"/cards/{card_id}",
            json={"status": status},
        )
        assert response.status_code == 200, (status, response.status_code)


# --------------------------------------------------------------------------
# The two denied moves (core instructor checks)
# --------------------------------------------------------------------------


def test_agent_cannot_approve_spec_to_ready(agent_client, admin_client, security_caplog):
    card_id = make_card(admin_client)

    response = agent_client.patch(
        f"/cards/{card_id}",
        json={"status": "ready"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": AGENT_FORBIDDEN_DETAIL}

    stored = admin_client.get(f"/cards/{card_id}").json()
    assert stored["status"] == "spec"

    # Exactly one denial event, and no success update event.
    denials = security_events(security_caplog, "authz.denied")
    assert len(denials) == 1
    assert denials[0]["reason"] == "agent_forbidden_transition"
    assert denials[0]["from_status"] == "spec"
    assert denials[0]["to_status"] == "ready"
    assert denials[0]["card_id"] == card_id
    assert denials[0]["status"] == 403
    assert security_events(security_caplog, "card.updated") == []


def test_agent_cannot_move_review_to_done(agent_client, admin_client, security_caplog):
    card_id = make_card(admin_client)
    advance(admin_client, card_id, "ready", "in_progress", "review")

    # The three human moves above legitimately produced card.updated
    # events; the assertion is that the denial adds no further ones.
    updates_before = len(security_events(security_caplog, "card.updated"))

    response = agent_client.patch(
        f"/cards/{card_id}",
        json={"status": "done"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": AGENT_FORBIDDEN_DETAIL}

    stored = admin_client.get(f"/cards/{card_id}").json()
    assert stored["status"] == "review"

    denials = security_events(security_caplog, "authz.denied")
    assert len(denials) == 1
    assert denials[0]["from_status"] == "review"
    assert denials[0]["to_status"] == "done"
    assert len(security_events(security_caplog, "card.updated")) == (
        updates_before
    )


# --------------------------------------------------------------------------
# Same denial for mixed payloads, and total rollback (nothing else touched)
# --------------------------------------------------------------------------


def test_agent_denial_with_extra_fields_changes_nothing(agent_client, admin_client, security_caplog):
    card_id = make_card(admin_client, title="keep me")

    response = agent_client.patch(
        f"/cards/{card_id}",
        json={
            "status": "ready",
            "title": "hijacked title",
            "description": "hijacked description",
            "assignee": "hijacked assignee",
        },
    )

    assert response.status_code == 403

    stored = admin_client.get(f"/cards/{card_id}").json()
    assert stored["status"] == "spec"
    assert stored["title"] == "keep me"
    assert stored["description"] == ""
    assert stored["assignee"] is None

    assert len(security_events(security_caplog, "authz.denied")) == 1
    assert security_events(security_caplog, "card.updated") == []


def test_agent_approval_denied_alongside_description_only_no_status(
    agent_client, admin_client
):
    """A pure description edit is not an approval and stays allowed."""
    card_id = make_card(admin_client)

    response = agent_client.patch(
        f"/cards/{card_id}",
        json={"description": "agent progress notes"},
    )

    assert response.status_code == 200
    assert admin_client.get(f"/cards/{card_id}").json()["status"] == "spec"


# --------------------------------------------------------------------------
# Allowed agent work and preserved human behavior
# --------------------------------------------------------------------------


def test_agent_can_still_pick_up_and_submit_for_review(agent_client, admin_client):
    """ready -> in_progress and in_progress -> review stay open: the agent
    does the work; it only cannot approve the spec or finish the card."""
    card_id = make_card(admin_client)
    advance(admin_client, card_id, "ready")

    started = agent_client.patch(
        f"/cards/{card_id}",
        json={"status": "in_progress"},
    )
    assert started.status_code == 200

    submitted = agent_client.patch(
        f"/cards/{card_id}",
        json={"status": "review"},
    )
    assert submitted.status_code == 200
    assert admin_client.get(f"/cards/{card_id}").json()["status"] == "review"


@pytest.mark.parametrize("client_name", ["member_client", "admin_client"])
def test_humans_keep_the_full_workflow(client_name, request):
    """N7-2 stands: no new restrictions on human roles."""
    client = request.getfixturevalue(client_name)

    card_id = make_card(client)

    for status in ("ready", "in_progress", "review", "done"):
        response = client.patch(f"/cards/{card_id}", json={"status": status})
        assert response.status_code == 200, (status, response.status_code)

    assert client.get(f"/cards/{card_id}").json()["status"] == "done"


# --------------------------------------------------------------------------
# Error precedence and existing contracts stay intact
# --------------------------------------------------------------------------


def test_agent_illegal_transition_is_still_409_not_403(agent_client, admin_client):
    """Skipping stages keeps the existing 409 contract for every role."""
    card_id = make_card(admin_client)

    response = agent_client.patch(
        f"/cards/{card_id}",
        json={"status": "done"},
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Illegal card status transition"}


def test_agent_missing_card_is_still_404(agent_client):
    response = agent_client.patch("/cards/99999", json={"status": "done"})
    assert response.status_code == 404


def test_agent_noop_status_stays_an_accepted_noop(agent_client, admin_client):
    """The documented no-op (current status accepted) is not a move and is
    not an approval; it must stay unchanged behavior."""
    card_id = make_card(admin_client)

    response = agent_client.patch(f"/cards/{card_id}", json={"status": "spec"})

    assert response.status_code == 200
    assert response.json()["status"] == "spec"


def test_agent_unauthenticated_patch_is_still_401(admin_client):
    card_id = make_card(admin_client)
    anonymous = TestClient(main_module.app)

    response = anonymous.patch(f"/cards/{card_id}", json={"status": "ready"})

    assert response.status_code == 401


def test_agent_create_path_cannot_forge_an_approved_card(agent_client, admin_client):
    """POST /cards always lands in spec: creation must not bypass the gate."""
    response = agent_client.post(
        "/cards",
        json={"title": "sneaky", "status": "done"},
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    assert admin_client.get(f"/cards/{card_id}").json()["status"] == "spec"


# --------------------------------------------------------------------------
# Board Assistant confirmation path (the only other way a move reaches PATCH)
# --------------------------------------------------------------------------


def make_tool_call(name, arguments, call_id="call-1"):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class FakeAssistantMessage:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []

    def model_dump(self, exclude_none=False):
        data = {
            "role": "assistant",
            "content": self.content,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments,
                    },
                }
                for call in self.tool_calls
            ],
        }
        if exclude_none:
            return {
                key: value
                for key, value in data.items()
                if value is not None
            }
        return data


def fake_response(content=None, tool_calls=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=FakeAssistantMessage(content, tool_calls))]
    )


def test_assistant_proposal_and_confirmation_cannot_move_an_agent_card(
    agent_client, admin_client, monkeypatch, security_caplog
):
    """The proposal is read-only and the frontend confirmation calls PATCH;
    both steps must leave the card unapproved."""
    card_id = make_card(admin_client, title="assistant target")

    calls = 0

    def fake_chat_completion(messages, **kwargs):
        nonlocal calls
        calls += 1

        if calls == 1:
            return fake_response(
                tool_calls=[
                    make_tool_call(
                        "move_card",
                        json.dumps({"card_id": card_id, "status": "ready"}),
                    )
                ]
            )

        return fake_response(content="Here is a proposed move.")

    monkeypatch.setattr(
        assistant_service,
        "chat_completion",
        fake_chat_completion,
    )

    chat = agent_client.post(
        "/assistant/chat",
        json={"message": f"Move card {card_id} to ready"},
    )

    assert chat.status_code == 200
    assert security_events(security_caplog, "card.updated") == []

    # Exactly what the frontend sends when the user clicks Confirm.
    confirm = agent_client.patch(f"/cards/{card_id}", json={"status": "ready"})

    assert confirm.status_code == 403
    assert admin_client.get(f"/cards/{card_id}").json()["status"] == "spec"

    denials = security_events(security_caplog, "authz.denied")
    assert len(denials) == 1
    assert denials[0]["card_id"] == card_id
    assert security_events(security_caplog, "card.updated") == []


# --------------------------------------------------------------------------
# Audit hygiene (M-13 conventions)
# --------------------------------------------------------------------------


def test_denial_event_never_contains_card_content(
    agent_client, admin_client, security_caplog
):
    secret_marker = "SECRET-CARD-MARKER-9f2e"
    card_id = make_card(admin_client, title=secret_marker)

    admin_client.patch(
        f"/cards/{card_id}",
        json={"description": secret_marker, "assignee": secret_marker},
    )

    response = agent_client.patch(
        f"/cards/{card_id}",
        json={"status": "ready"},
    )
    assert response.status_code == 403

    denial_events = security_events(security_caplog, "authz.denied")
    assert len(denial_events) == 1
    payload = denial_events[0]

    # Safe metadata only: identifiers and enum values, never content.
    # (The conftest agent is the third created user: admin=1, member=2.)
    assert payload["event"] == "authz.denied"
    assert payload["outcome"] == "failure"
    assert payload["actor_id"] == 3
    assert payload["card_id"] == card_id
    assert payload["route"] == "/cards/{card_id}"
    assert payload["method"] == "PATCH"

    dumped = json.dumps(payload, ensure_ascii=False)
    assert secret_marker not in dumped
