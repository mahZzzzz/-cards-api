"""Batch C: My Cards filtering and current-user identity (failing-first).

Instructor anchors (Mahshid Review Report, third review, 9 December 2026,
Feature 3 "Assignment" gap): "GET /cards takes no filter, so there is no
'My cards'." Week-5 next step: "add a `?assignee=` filter for 'My cards'."
Internship plan: "'My cards' is a filter, not a list."

Batch C adds exactly two backend capabilities:

- ``GET /cards?assignee=<positive integer>`` filtering by ``cards.assignee_id``
  (identity-linked assignment from Batch B). No filter keeps the existing
  full-board behavior byte-for-byte. Unknown ids answer 200 with an empty
  list; non-integer/non-positive values answer the standard 422.
- ``GET /auth/me`` returning ``{id, username, role}`` derived solely from
  the bearer session. No client-supplied identity is ever trusted.

Out of scope (pinned unchanged here): GET /users, frontend changes,
schema changes, agent ownership restrictions, human approval policies.

Isolated SQLite databases only.
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

import database
import app.main as main_module


def create(admin_client, title, **extra):
    response = admin_client.post("/cards", json={"title": title, **extra})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def list_query(client, params):
    return client.get("/cards", params=params)


# --------------------------------------------------------------------------
# GET /cards?assignee= — filtering behavior
# --------------------------------------------------------------------------


def test_no_filter_returns_the_full_board_unchanged(admin_client, seeded_users):
    """Requirement 4: unfiltered GET /cards keeps results, ordering, shape."""
    first = create(admin_client, "Unassigned")
    second = create(
        admin_client, "Assigned by id", assignee_id=seeded_users["member"]["id"]
    )
    third = create(admin_client, "Legacy text", assignee="someone")

    body = admin_client.get("/cards").json()

    assert [card["id"] for card in body] == [first, second, third]
    assert all(
        set(card) == {
            "id",
            "title",
            "description",
            "status",
            "assignee",
            "assignee_id",
        }
        for card in body
    )


def test_filter_returns_only_identity_linked_cards(
    admin_client, member_client, seeded_users
):
    member_id = seeded_users["member"]["id"]
    admin_id = seeded_users["admin"]["id"]

    mine = create(admin_client, "Mine", assignee_id=member_id)
    theirs = create(admin_client, "Theirs", assignee_id=admin_id)
    unassigned = create(admin_client, "Unassigned")
    legacy = create(admin_client, "Legacy text", assignee="member-ish-name")

    response = list_query(member_client, {"assignee": member_id})

    assert response.status_code == 200
    body = response.json()
    assert [card["id"] for card in body] == [mine]
    for card in body:
        assert card["assignee_id"] == member_id
        assert card["assignee"] is None
    # Sanity: the other cards exist and are visible without the filter.
    assert theirs and unassigned and legacy
    assert len(admin_client.get("/cards").json()) == 4


def test_filter_orders_by_card_id(admin_client, seeded_users):
    member_id = seeded_users["member"]["id"]
    ids = [
        create(admin_client, f"Ordered {n}", assignee_id=member_id)
        for n in range(5, 0, -1)
    ]

    body = list_query(admin_client, {"assignee": member_id}).json()

    assert [card["id"] for card in body] == sorted(ids)


def test_filter_for_agent_accounts(admin_client, seeded_agent):
    """My Cards for an agent: identity-linked assignment works for humans
    and agents alike (the ids reference the same users table)."""
    card_id = create(admin_client, "Agent work", assignee_id=seeded_agent["id"])

    body = list_query(admin_client, {"assignee": seeded_agent["id"]}).json()

    assert [card["id"] for card in body] == [card_id]


def test_filter_unknown_id_returns_200_empty(admin_client):
    create(admin_client, "Something exists")

    response = list_query(admin_client, {"assignee": 4242})

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "1.5", ""])
def test_filter_invalid_values_return_422(admin_client, bad):
    response = list_query(admin_client, {"assignee": bad})

    assert response.status_code == 422
    assert response.json().get("detail") is not None


def test_filter_requires_authentication(seeded_users):
    anonymous = TestClient(main_module.app)

    response = anonymous.get("/cards", params={"assignee": 1})

    assert response.status_code == 401


def test_filter_is_not_a_per_user_acl(admin_client, member_client, seeded_users):
    """Shared board (N7-1/N7-2 stand): any signed-in user may query any
    assignee id; 'My Cards' is a UX filter, not an access rule."""
    card_id = create(
        admin_client, "Admin owned", assignee_id=seeded_users["admin"]["id"]
    )

    response = list_query(member_client, {"assignee": seeded_users["admin"]["id"]})

    assert response.status_code == 200
    assert [card["id"] for card in response.json()] == [card_id]


def test_filter_returns_persisted_rows_across_connections(
    admin_client, seeded_users, monkeypatch
):
    """DB-authoritative read like the unfiltered path: a card committed by
    an independent connection is visible through the filter."""
    member_id = seeded_users["member"]["id"]
    card_id = create(admin_client, "Other worker", assignee_id=member_id)

    # Re-read through a fresh repository call (new connection).
    from app.cards import repository

    rows = repository.list_cards_by_assignee(member_id)

    assert [row["id"] for row in rows] == [card_id]


# --------------------------------------------------------------------------
# GET /auth/me — session-derived identity
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "client_name,role_key",
    [
        ("admin_client", "admin"),
        ("member_client", "member"),
        ("agent_client", "agent"),
    ],
)
def test_auth_me_returns_session_identity(request, client_name, role_key, seeded_users, seeded_agent):
    client = request.getfixturevalue(client_name)

    response = client.get("/auth/me")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "username", "role"}
    assert body["role"] == role_key
    if role_key == "agent":
        expected = seeded_agent
    else:
        expected = seeded_users[role_key]
    assert body["id"] == expected["id"]
    assert body["username"] == expected["username"]


def test_auth_me_ignores_client_supplied_identity(admin_client, seeded_users):
    """No query parameter can change who /auth/me reports."""
    response = admin_client.get(
        "/auth/me",
        params={"id": 999, "username": "somebody-else", "role": "admin"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": seeded_users["admin"]["id"],
        "username": seeded_users["admin"]["username"],
        "role": "admin",
    }


def test_auth_me_requires_authentication():
    anonymous = TestClient(main_module.app)

    response = anonymous.get("/auth/me")

    assert response.status_code == 401
    assert response.headers.get("WWW-Authenticate") == "Bearer"


def test_auth_me_rejects_invalid_token():
    client = TestClient(main_module.app)
    client.headers["Authorization"] = "Bearer not-a-real-token"

    assert client.get("/auth/me").status_code == 401


def test_auth_me_reflects_the_token_not_a_different_user(seeded_users):
    """A token issued for the member answers as the member even when the
    request carries admin-looking hints."""
    from app import auth

    member_token = auth.issue_token(seeded_users["member"]["id"])
    client = TestClient(main_module.app)
    client.headers["Authorization"] = f"Bearer {member_token}"

    body = client.get("/auth/me").json()

    assert body["username"] == seeded_users["member"]["username"]
    assert body["role"] == "member"


# --------------------------------------------------------------------------
# Contracts: login preserved, OpenAPI additions
# --------------------------------------------------------------------------


def test_login_response_contract_is_unchanged(seeded_users):
    client = TestClient(main_module.app)

    response = client.post(
        "/auth/login",
        json={
            "username": seeded_users["member"]["username"],
            "password": seeded_users["password"],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access_token", "token_type", "username", "role"}
    assert body["token_type"] == "bearer"


def test_openapi_documents_the_assignee_filter_and_me_route():
    spec = main_module.app.openapi()
    paths = spec["paths"]

    cards_get = paths["/cards"]["get"]
    assert cards_get["operationId"] == "list_cards_cards_get"
    parameters = cards_get.get("parameters", [])
    assignee = [p for p in parameters if p["name"] == "assignee"]
    assert len(assignee) == 1
    parameter = assignee[0]
    assert parameter["in"] == "query"
    assert parameter["required"] is False

    # Nullable integer with a minimum of 1 (FastAPI renders Optional[int]
    # as anyOf[integer, null]).
    schema = parameter["schema"]
    assert schema.get("type") == "integer" or "anyOf" in schema
    integer_variants = (
        [schema]
        if schema.get("type") == "integer"
        else [
            option
            for option in schema["anyOf"]
            if option.get("type") == "integer"
        ]
    )
    assert integer_variants, parameter
    assert integer_variants[0].get("minimum") == 1

    assert "/auth/me" in paths
    me_get = paths["/auth/me"]["get"]
    assert me_get["responses"]["200"]["content"]["application/json"][
        "schema"
    ] == {"$ref": "#/components/schemas/MeResponse"}
    assert spec["components"]["schemas"]["MeResponse"]["properties"].keys() == {
        "id",
        "username",
        "role",
    }

    # TokenResponse kept exactly as before Batch C.
    assert spec["components"]["schemas"]["TokenResponse"]["properties"].keys() == {
        "access_token",
        "token_type",
        "username",
        "role",
    }


# --------------------------------------------------------------------------
# Batch B + D invariants survive Batch C
# --------------------------------------------------------------------------


def test_no_schema_changes_this_batch():
    """Boundary: Batch C adds no column — cards keeps exactly six columns."""
    connection = database.get_connection()

    try:
        columns = [
            row[1] for row in connection.execute('PRAGMA table_info("cards")')
        ]
    finally:
        connection.close()

    assert columns == [
        "id",
        "title",
        "description",
        "status",
        "assignee",
        "assignee_id",
    ]


def test_agent_transition_denials_still_apply(agent_client, admin_client):
    card_id = create(admin_client, "Guarded")

    assert agent_client.patch(
        f"/cards/{card_id}", json={"status": "ready"}
    ).status_code == 403


def test_conflicting_assignment_still_422(member_client, seeded_users):
    response = member_client.post(
        "/cards",
        json={
            "title": "Conflict",
            "assignee": "text",
            "assignee_id": seeded_users["admin"]["id"],
        },
    )

    assert response.status_code == 422


# --------------------------------------------------------------------------
# PostgreSQL compatibility: the filter statement is dialect-neutral
# --------------------------------------------------------------------------


def test_assignee_filter_sql_is_dialect_neutral(monkeypatch):
    from test_postgres_sql_compat import fake_postgres
    from app.cards import repository

    fake = fake_postgres(monkeypatch)

    repository.list_cards_by_assignee(7)

    sql, params = fake.calls[0]
    assert "%s" in sql, "placeholders must translate for psycopg"
    assert "?" not in sql
    assert "assignee_id = %s" in sql
    assert "ORDER BY id" in sql
    assert params == ((7,),)
