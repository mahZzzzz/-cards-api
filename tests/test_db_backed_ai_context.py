"""Batch D5: the AI Assistant and PRD Preview read committed database state.

D1–D4 made the card and comment routes database-authoritative, but the two AI
routes in ``app/main.py`` still built their board context from
``state.snapshot_cards()`` — a per-process mirror that never sees another
worker's commits and keeps ghost entries after another worker's deletes. That
made assistant answers, proposal validation, and the PRD ``possible_duplicate``
flags depend on stale reads.

Both routes now call ``app.cards.repository.list_cards()`` (one ``SELECT ...
ORDER BY id`` on a fresh connection) through the existing threadpool pattern.
These tests pin the new contract through independent connections, reusing the
D1–D4 seams:

* ``commit_like_other_worker`` (from ``test_db_backed_card_writes``) deletes a
  row the way a second worker would, leaving this process's cache stale.
* ``repository.create_card`` commits a card without touching the cache, like a
  second worker's create.

Deliberately not repeated here (existing coverage):

* ``test_assistant.py``: the full single-process proposal/validation contract
  (one proposal per turn, tool errors, author enforcement, no writes before
  confirmation).
* ``test_prd_preview.py`` / ``test_ai_limits.py``: upload limits, quotas, OCR
  gating, response shape.
* ``test_cross_worker_consistency.py`` / ``test_db_backed_*.py``: durability,
  transaction races, write-path authority.
* ``test_event_loop_nonblocking.py``: blocking calls stay off the loop.

SQLite-only: every connection comes from ``database.get_connection()`` against
the isolated temporary database from ``conftest.py``; the real ``cards.db`` is
never touched, and no real LLM or embedding work runs.
"""

import json

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import assistant_service
import prd_service
from app import state
from app.cards import repository
from schemas import Breakdown, CardDraft

# Reuse the D2/D4 independent-connection write helper instead of duplicating it.
from test_db_backed_card_writes import commit_like_other_worker

# Reuse the D-series assistant fakes (tool-call/response builders) rather than
# redefining the scripted-LLM machinery.
from test_assistant import fake_response, make_tool_call


PDF_BYTES = b"%PDF-1.4 probe document for the D5 context tests"


def create_card_like_other_worker(title: str) -> int:
    """Persist a card through the repository, bypassing this process cache.

    The repository opens its own connection and allocates the ID from the
    durable counter, so the row is committed exactly as a second worker
    process would commit it: invisible to ``state.cards``.
    """

    return repository.create_card(
        {
            "title": title,
            "description": "",
            "status": "spec",
            "assignee": None,
        }
    )


def chat_board_context(admin_client, monkeypatch):
    """Send one chat request and return the card dicts the route provided.

    ``answer_board_request`` is stubbed at the route boundary (the pattern
    ``test_event_loop_nonblocking`` uses) so the test observes exactly the
    context list the route assembled, without any LLM.
    """

    seen = {}

    def fake_answer(message, cards, username):
        seen["cards"] = cards
        return "stubbed reply", None

    monkeypatch.setattr(
        main_module,
        "answer_board_request",
        fake_answer,
    )

    response = admin_client.post(
        "/assistant/chat",
        json={"message": "What is on the board?"},
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "stubbed reply"
    return seen["cards"]


def preview_existing_cards(admin_client, monkeypatch):
    """Run one preview and return the existing-card list handed to generation.

    ``generate_prd_breakdown`` is stubbed at the route boundary so the test
    observes the list the route assembled for duplicate detection.
    """

    seen = {}

    def fake_breakdown(pdf_path, use_ocr, existing_cards):
        seen["existing_cards"] = existing_cards
        return Breakdown(cards=[], ambiguities=[])

    monkeypatch.setattr(main_module, "pdf_page_count", lambda path: 1)
    monkeypatch.setattr(main_module, "generate_prd_breakdown", fake_breakdown)

    response = admin_client.post(
        "/prd/preview",
        files={"file": ("spec.pdf", PDF_BYTES, "application/pdf")},
    )

    assert response.status_code == 200, response.text
    return seen["existing_cards"]


# ---------------------------------------------------------------------------
# Assistant context is the committed board, not the per-process mirror
# ---------------------------------------------------------------------------


def test_assistant_context_includes_a_card_committed_by_another_worker(
    admin_client,
    monkeypatch,
):
    card_id = create_card_like_other_worker("Fresh from worker two")

    # The stale mirror this route used to read never saw the row.
    assert card_id not in state.cards

    cards = chat_board_context(admin_client, monkeypatch)

    rows = {card["id"]: card for card in cards}
    assert card_id in rows
    assert rows[card_id]["title"] == "Fresh from worker two"
    assert rows[card_id]["status"] == "spec"


def test_assistant_context_excludes_a_card_deleted_by_another_worker(
    admin_client,
    monkeypatch,
):
    card_id = admin_client.post(
        "/cards", json={"title": "Deleted elsewhere"}
    ).json()["id"]
    assert card_id in state.cards

    # A second worker removes the row directly; this process cache keeps the
    # ghost, exactly the state the snapshot-based route used to serve.
    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card_id,))
    assert card_id in state.cards

    cards = chat_board_context(admin_client, monkeypatch)

    assert card_id not in {card["id"] for card in cards}
    assert admin_client.get(f"/cards/{card_id}").status_code == 404


def test_assistant_move_proposal_for_an_external_card_confirms_over_http(
    admin_client,
    monkeypatch,
):
    """A DB-backed card is proposable and the D2 confirmation stays intact.

    Before D5 the assistant rejected this card as "not found" because only the
    other worker's cache-less create existed. Now the proposal validates
    against the committed row, and the frontend's confirmation PATCH runs the
    unchanged database-authoritative transition.
    """

    card_id = create_card_like_other_worker("Proposable elsewhere")

    calls = {"count": 0}

    def scripted_chat_completion(messages, **kwargs):
        calls["count"] += 1

        if calls["count"] == 1:
            return fake_response(
                tool_calls=[
                    make_tool_call(
                        name="propose_move_card",
                        arguments=json.dumps(
                            {"card_id": card_id, "status": "ready"}
                        ),
                    )
                ]
            )

        tool_result = json.loads(messages[-1]["content"])
        assert "proposal" in tool_result, tool_result

        return fake_response(content="Please confirm the proposed change.")

    monkeypatch.setattr(
        assistant_service,
        "chat_completion",
        scripted_chat_completion,
    )

    response = admin_client.post(
        "/assistant/chat",
        json={"message": "Move it to ready"},
    )

    assert response.status_code == 200
    assert response.json()["proposal"] == {
        "action": "move_card",
        "card_id": card_id,
        "status": "ready",
    }

    # No write happened until confirmation; the confirm runs the unchanged
    # database-authoritative PATCH.
    assert admin_client.get(f"/cards/{card_id}").json()["status"] == "spec"

    confirmed = admin_client.patch(
        f"/cards/{card_id}", json={"status": "ready"}
    )

    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "ready"


def test_assistant_context_rows_keep_the_previous_shape(admin_client, monkeypatch):
    """The raw rows are shape-compatible with the dumped CardRead models.

    ``assistant_service`` reads ``id``/``title``/``description``/``status`` and
    compares ``status`` to the enum values, so the swap must not change key
    names, value types, or the ID-ordered listing the cache produced.
    """

    first = admin_client.post(
        "/cards", json={"title": "Shape one", "description": "first"}
    ).json()["id"]
    second = create_card_like_other_worker("Shape two")

    cards = chat_board_context(admin_client, monkeypatch)

    # Rows arrive in creation (ID) order, like the cached dump did.
    assert [card["id"] for card in cards] == [first, second]

    by_id = {card["id"]: card for card in cards}
    assert set(by_id[first]) == {
        "id",
        "title",
        "description",
        "status",
        "assignee",
    }
    assert by_id[first]["status"] == "spec"
    assert isinstance(by_id[first]["assignee"], (str, type(None)))
    assert by_id[second]["title"] == "Shape two"


# ---------------------------------------------------------------------------
# PRD Preview duplicate detection sees the committed board
# ---------------------------------------------------------------------------


def test_prd_preview_receives_cards_committed_by_another_worker(
    admin_client,
    monkeypatch,
):
    external_id = create_card_like_other_worker("Preview-invisible mirror miss")

    existing = preview_existing_cards(admin_client, monkeypatch)

    assert external_id not in state.cards  # the mirror the route used to read
    assert external_id in {card["id"] for card in existing}


def test_prd_preview_excludes_cards_deleted_by_another_worker(
    admin_client,
    monkeypatch,
):
    doomed_id = admin_client.post(
        "/cards", json={"title": "Ghost for the mirror"}
    ).json()["id"]
    commit_like_other_worker(
        "DELETE FROM cards WHERE id = ?", (doomed_id,)
    )
    assert doomed_id in state.cards  # stale ghost, as the old source served it

    existing = preview_existing_cards(admin_client, monkeypatch)

    assert doomed_id not in {card["id"] for card in existing}


def test_prd_preview_duplicate_flag_follows_the_committed_board(
    admin_client,
    monkeypatch,
):
    """End-to-end through the real generation pipeline with fakes for AI work.

    A title-keyword ``similar_cards`` stub replaces the embedding model (no
    external AI or paid calls) and reads the ``existing_cards`` list it is
    actually given, so a ``possible_duplicate`` flag on the external card can
    only appear if the route sourced committed state rather than the stale
    cache.
    """

    external_id = create_card_like_other_worker("Persisted by the other worker")
    assert external_id not in state.cards

    monkeypatch.setattr(main_module, "pdf_page_count", lambda path: 1)
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: [
            {"heading": "Page 1", "page": 1, "text": "Ship the login flow."}
        ],
    )
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        lambda **kwargs: Breakdown(
            cards=[
                CardDraft(
                    title="Persisted by the other worker",
                    goal="Matches the committed card.",
                    acceptance_criteria=["No second copy exists."],
                    dependencies=[],
                    prd_section="Page 1",
                    possible_duplicate=False,
                )
            ],
            ambiguities=[],
        ),
    )

    def fake_similar_cards(text, existing_cards, threshold=0.50):
        # B1.2: the draft query is "<title>\n<goal>"; match on its title line.
        draft_title = text.split("\n", 1)[0]
        return [
            {"id": card["id"], "title": card["title"], "similarity": 1.0}
            for card in existing_cards
            if card["title"] == draft_title
        ]

    monkeypatch.setattr(prd_service, "similar_cards", fake_similar_cards)

    response = admin_client.post(
        "/prd/preview",
        files={"file": ("spec.pdf", PDF_BYTES, "application/pdf")},
    )

    assert response.status_code == 200, response.text
    drafts = response.json()["cards"]
    assert len(drafts) == 1
    assert drafts[0]["possible_duplicate"] is True
