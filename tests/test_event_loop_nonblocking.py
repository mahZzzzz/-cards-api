"""Batch C: synchronous database work must stay off the event loop.

Two families of regression tests:

* Loop-freeze probes drive ``app.main.app`` through ``httpx.ASGITransport``
  on one shared asyncio loop, with one database touch replaced by a stub
  that parks its caller on a ``threading.Event``. A converted route runs on
  the worker threadpool, so ``/health`` still answers and the stub records
  that it ran off the loop thread. A route that still executed its
  database work on the loop would freeze the loop and fail the probe.
  (Starlette's ``TestClient`` cannot show this: it builds a fresh portal,
  and therefore a fresh event loop, per request.)

* Thread-contention tests fire real concurrent requests at the converted
  routes and assert the invariants the shared ``app.state.lock`` preserves:
  unique atomic IDs, a cache that agrees with SQLite, and no card
  resurrected or foreign-key 500 by an interleaved delete.

SQLite-only: no PostgreSQL server or driver is required, and the isolated
temporary database fixture from ``conftest.py`` applies to every test.
"""

import asyncio
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import app.state as state
import database
from schemas import Breakdown
from app.cards import repository as card_repository
import app.main as main_module

# Generous upper bounds: on a free event loop /health answers in
# milliseconds, while a loop-blocking handler parks the probe for
# BLOCK_TIMEOUT seconds before the assertions can fail.
BLOCK_TIMEOUT = 5.0
START_TIMEOUT = 5.0
HEALTH_BUDGET = 2.0
FAST_OK = 1.0


def bearer_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _blocking_probe(
    monkeypatch,
    target,
    function_name,
    fire,
    headers,
):
    """Run one request while its database touch is parked off-loop.

    Returns the ``(response, health_seconds, stub_thread_ident)`` triple.
    The request is fired, ``/health`` is timed against a strict budget, and
    the parked call is released only afterwards.
    """

    release = threading.Event()
    started = threading.Event()
    observed = {}

    original = getattr(target, function_name)

    def stub(*args, **kwargs):
        observed["thread"] = threading.get_ident()
        started.set()
        release.wait(BLOCK_TIMEOUT)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, function_name, stub)

    async def probe():
        transport = httpx.ASGITransport(app=main_module.app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers=headers,
        ) as client:
            loop_thread = threading.get_ident()
            slow = asyncio.create_task(fire(client))

            deadline = time.monotonic() + START_TIMEOUT
            while not started.is_set():
                if time.monotonic() > deadline:
                    pytest.fail(
                        f"{function_name} was never reached by the request"
                    )
                await asyncio.sleep(0.01)

            try:
                health = await asyncio.wait_for(
                    client.get("/health"),
                    timeout=HEALTH_BUDGET,
                )
            except asyncio.TimeoutError:
                release.set()
                pytest.fail(
                    f"/health stalled while {function_name} ran: the "
                    "request kept its database work on the event loop"
                )

            health_seconds = None
            if health.status_code == 200:
                health_started = time.monotonic()
                await client.get("/health")
                health_seconds = time.monotonic() - health_started

            release.set()
            response = await asyncio.wait_for(slow, timeout=BLOCK_TIMEOUT)

            assert health.status_code == 200
            assert observed["thread"] != loop_thread
            return response, health_seconds

    try:
        return asyncio.run(probe())
    finally:
        # Never leave the parked worker waiting if the probe body failed.
        release.set()


# --- loop-freeze probes ------------------------------------------------------


def test_create_card_route_keeps_database_write_off_the_loop(
    monkeypatch,
    admin_token,
):
    async def fire(client):
        return await client.post("/cards", json={"title": "probe card"})

    response, health_seconds = _blocking_probe(
        monkeypatch,
        card_repository,
        "create_card",
        fire,
        bearer_headers(admin_token),
    )

    assert response.status_code == 201
    assert health_seconds < FAST_OK


def test_update_card_route_keeps_database_write_off_the_loop(
    monkeypatch,
    admin_client,
    admin_token,
):
    card_id = admin_client.post(
        "/cards",
        json={"title": "update probe"},
    ).json()["id"]

    async def fire(client):
        return await client.patch(
            f"/cards/{card_id}",
            json={"title": "renamed off-loop"},
        )

    response, health_seconds = _blocking_probe(
        monkeypatch,
        card_repository,
        "update_card",
        fire,
        bearer_headers(admin_token),
    )

    assert response.status_code == 200
    assert response.json()["title"] == "renamed off-loop"
    assert health_seconds < FAST_OK


def test_delete_card_route_keeps_database_write_off_the_loop(
    monkeypatch,
    admin_client,
    admin_token,
):
    card_id = admin_client.post(
        "/cards",
        json={"title": "delete probe"},
    ).json()["id"]

    async def fire(client):
        return await client.delete(f"/cards/{card_id}")

    response, health_seconds = _blocking_probe(
        monkeypatch,
        card_repository,
        "delete_card",
        fire,
        bearer_headers(admin_token),
    )

    assert response.status_code == 204
    assert health_seconds < FAST_OK


def test_create_comment_route_keeps_database_write_off_the_loop(
    monkeypatch,
    admin_client,
    admin_token,
):
    card_id = admin_client.post(
        "/cards",
        json={"title": "comment probe"},
    ).json()["id"]

    async def fire(client):
        return await client.post(
            f"/cards/{card_id}/comments",
            json={"text": "noted"},
        )

    response, health_seconds = _blocking_probe(
        monkeypatch,
        database,
        "create_comment",
        fire,
        bearer_headers(admin_token),
    )

    assert response.status_code == 201
    assert response.json()["text"] == "noted"
    assert health_seconds < FAST_OK


def test_assistant_chat_quota_gate_runs_off_the_loop(
    monkeypatch,
    admin_token,
):
    # The provider call is already threaded; keep it inert and instant so
    # only the quota gate's database touch is under test.
    monkeypatch.setattr(
        main_module,
        "answer_board_request",
        lambda message, cards, username: ("stubbed reply", None),
    )

    async def fire(client):
        return await client.post(
            "/assistant/chat",
            json={"message": "probe question"},
        )

    response, health_seconds = _blocking_probe(
        monkeypatch,
        database,
        "consume_ai_quotas",
        fire,
        bearer_headers(admin_token),
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "stubbed reply"
    assert health_seconds < FAST_OK


def test_prd_preview_quota_gate_runs_off_the_loop(
    monkeypatch,
    admin_token,
):
    # Upload validation stays real (magic bytes checked); page counting and
    # generation are already threaded stubs so only the quota gate blocks.
    monkeypatch.setattr(main_module, "pdf_page_count", lambda path: 1)

    def fake_breakdown(path, use_ocr, existing_cards):
        assert isinstance(existing_cards, list)
        return Breakdown(cards=[], ambiguities=[])

    monkeypatch.setattr(
        main_module,
        "generate_prd_breakdown",
        fake_breakdown,
    )

    async def fire(client):
        return await client.post(
            "/prd/preview",
            files={"file": ("spec.pdf", b"%PDF-1.4 probe document")},
        )

    response, health_seconds = _blocking_probe(
        monkeypatch,
        database,
        "consume_ai_quotas",
        fire,
        bearer_headers(admin_token),
    )

    assert response.status_code == 200
    assert response.json()["cards"] == []
    assert health_seconds < FAST_OK


# --- snapshot reads never see a torn iteration -------------------------------


def test_concurrent_card_writes_and_snapshot_reads(admin_token):
    def make_client():
        client = TestClient(main_module.app)
        client.headers.update(bearer_headers(admin_token))
        return client

    writers = 8
    readers = 8
    barrier = threading.Barrier(writers + readers)
    created_ids = []
    failures = []

    def writer(index):
        try:
            barrier.wait(BLOCK_TIMEOUT)
            response = make_client().post(
                "/cards",
                json={"title": f"race card {index}"},
            )
            assert response.status_code == 201, response.status_code
            created_ids.append(response.json()["id"])
        except Exception as error:  # noqa: BLE001 - reported below
            failures.append(error)

    def reader():
        try:
            barrier.wait(BLOCK_TIMEOUT)
            for _ in range(5):
                listing = make_client().get("/cards")
                assert listing.status_code == 200, listing.status_code
            snapshot = state.snapshot_cards()
            assert len(snapshot) == len(state.cards)
        except Exception as error:  # noqa: BLE001 - reported below
            failures.append(error)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(writers)]
    threads += [threading.Thread(target=reader) for _ in range(readers)]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(BLOCK_TIMEOUT * 4)
        assert not thread.is_alive()

    assert failures == []
    assert len(created_ids) == writers
    assert len(set(created_ids)) == writers, "threaded writers reused an ID"

    stored_ids = {row["id"] for row in database.load_cards()}
    assert stored_ids == set(created_ids)
    # The in-memory cache and SQLite agree after the concurrent burst.
    assert set(state.cards) == stored_ids


def test_concurrent_comment_writes_cannot_resurrect_a_deleted_card(
    admin_client,
    admin_token,
):
    card_id = admin_client.post(
        "/cards",
        json={"title": "doomed card"},
    ).json()["id"]

    def make_client():
        client = TestClient(main_module.app)
        client.headers.update(bearer_headers(admin_token))
        return client

    commenters = 4
    barrier = threading.Barrier(commenters + 1)
    outcomes = []
    failures = []

    def commenter(index):
        try:
            barrier.wait(BLOCK_TIMEOUT)
            response = make_client().post(
                f"/cards/{card_id}/comments",
                json={"text": f"note {index}"},
            )
            outcomes.append(("comment", response.status_code))
        except Exception as error:  # noqa: BLE001 - reported below
            failures.append(error)

    def deleter():
        try:
            barrier.wait(BLOCK_TIMEOUT)
            response = make_client().delete(f"/cards/{card_id}")
            outcomes.append(("delete", response.status_code))
        except Exception as error:  # noqa: BLE001 - reported below
            failures.append(error)

    threads = [
        threading.Thread(target=commenter, args=(i,))
        for i in range(commenters)
    ]
    threads.append(threading.Thread(target=deleter))

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(BLOCK_TIMEOUT * 4)
        assert not thread.is_alive()

    assert failures == []
    assert [code for kind, code in outcomes if kind == "delete"] == [204]

    # Every comment either won the lock before the delete (then it was
    # cascade-deleted with its card) or saw the gone card and got 404. A
    # foreign-key 500 would mean the locked check-then-insert was broken.
    for kind, code in outcomes:
        if kind == "comment":
            assert code in (201, 404), code

    assert card_id not in state.cards
    assert card_id not in {row["id"] for row in database.load_cards()}
    assert not any(
        comment.card_id == card_id for comment in state.comments.values()
    )
    assert not any(
        row["card_id"] == card_id for row in database.load_comments()
    )


def test_concurrent_update_and_delete_cannot_resurrect_a_card(
    admin_client,
    admin_token,
):
    card_id = admin_client.post(
        "/cards",
        json={"title": "update vs delete"},
    ).json()["id"]

    def make_client():
        client = TestClient(main_module.app)
        client.headers.update(bearer_headers(admin_token))
        return client

    outcomes = {}

    def patcher():
        response = make_client().patch(
            f"/cards/{card_id}",
            json={"title": "edited"},
        )
        outcomes["patch"] = response.status_code

    def deleter():
        response = make_client().delete(f"/cards/{card_id}")
        outcomes["delete"] = response.status_code

    threads = [
        threading.Thread(target=patcher),
        threading.Thread(target=deleter),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(BLOCK_TIMEOUT * 4)

    assert outcomes["delete"] == 204
    # The update either fully preceded the delete or got 404 after it; the
    # database-authoritative UPDATE (never a UPSERT) can never re-create the
    # row once the delete won.
    assert outcomes["patch"] in (200, 404), outcomes
    assert card_id not in state.cards
    assert card_id not in {row["id"] for row in database.load_cards()}
