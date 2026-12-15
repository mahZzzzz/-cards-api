"""Batch D4: cross-worker consistency on a live PostgreSQL server (opt-in).

The SQLite suite (``test_cross_worker_consistency.py``) proves the
cross-worker invariants through ``BEGIN IMMEDIATE``, which locks the whole
database writer. PostgreSQL never takes that lock: :func:`update_card` and
:func:`delete_card` rely on the row-level ``SELECT ... FOR UPDATE`` locks in
``app/cards/repository.py``. Offline tests pin the statement shape and the D3
follow-up covers the comment-vs-delete seam, but two real-server behaviors
were still unproven:

* an update holding its row lock while a delete arrives -- the delete must
  queue behind the row lock (not deadlock, not resurrect, not error) and the
  final durable state must be identical to the SQLite serialization;
* concurrent legal status transitions from independent connections -- each
  writer must validate against the *re-read* locked row (READ COMMITTED
  ``FOR UPDATE`` re-evaluates after the wait), so the linear chain invariant
  holds on the real backend too.

Each test opens one connection per worker exactly as the application does
(every repository call is its own connection), is synchronised by events so
the interleaving is forced rather than lucky, and writes only rows tagged
with the per-test ``live_prefix`` marker, which teardown removes. Ordinary
pytest runs skip the whole module; opt-in requirements and the safe manual
command are documented in ``tests/test_postgres_live.py``.
"""

from __future__ import annotations

import threading

import pytest

import database
from app.cards import repository, service
from app.models import CardStatus

# Reuse the Batch 2 harness (URL/opt-in/driver rules, target validation, the
# backend guard fixture, the cleanup prefix and the card payload helper)
# rather than re-implementing it.
import test_postgres_live as live
from test_postgres_live import card_payload, live_prefix, live_postgres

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

HOLD = 10.0
JOIN = 20.0


@pytest.fixture(autouse=True)
def live_race_backend(live_postgres):
    """Force the reused Batch 2 backend guard before every test here.

    ``live_postgres`` validates the URL, re-checks that ``get_connection``
    returns the PostgreSQL adapter, that ``current_database()`` is
    ``cards_api_test`` and that the Alembic baseline tables exist.
    """

    yield


def test_update_holding_the_row_lock_serializes_a_concurrent_delete(live_prefix):
    """The PostgreSQL counterpart of the SQLite update-vs-delete seam test.

    The update parks inside its transaction *after* taking ``SELECT ... FOR
    UPDATE`` on the card row; the delete starts only while that lock is held.
    PostgreSQL must queue the delete's parent-card ``FOR UPDATE`` behind the
    row lock, so the serialization is fixed by event ordering: the update
    lands fully, the delete lands fully afterwards, and the row stays deleted
    -- the row-lock path cannot resurrect it.
    """

    card_id = database.create_card(card_payload(live_prefix, "seam"))

    locked = threading.Event()
    release = threading.Event()
    deleter_started = threading.Event()
    outcomes: dict = {}
    errors: list = []

    def parking_transform(row):
        locked.set()
        assert release.wait(HOLD), "the parked update was never released"
        return {**row, "title": f"{live_prefix}-updated-under-lock"}

    def updater():
        try:
            outcomes["update"] = repository.update_card(
                card_id, parking_transform
            )
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(("update", error))
        finally:
            release.set()  # never leave the deleter waiting

    def deleter():
        deleter_started.set()
        try:
            outcomes["delete"] = repository.delete_card(card_id)
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(("delete", error))

    update_thread = threading.Thread(target=updater)
    delete_thread = threading.Thread(target=deleter)

    update_thread.start()
    assert locked.wait(HOLD), "the update never reached its locked section"

    delete_thread.start()
    assert deleter_started.wait(HOLD)
    release.set()

    for thread in (update_thread, delete_thread):
        thread.join(JOIN)
        assert not thread.is_alive()

    assert errors == []
    assert outcomes["update"]["title"] == f"{live_prefix}-updated-under-lock"
    assert outcomes["delete"] is True

    # A fresh connection sees exactly the serialized end state: the update
    # landed, then the delete landed, and nothing was resurrected.
    assert repository.get_card(card_id) is None
    assert repository.list_comments(card_id) == []


def test_concurrent_status_transitions_follow_the_persisted_row(live_prefix):
    """Two workers race ``spec -> ready``, two race ``ready -> in_progress``.

    Each worker calls ``repository.update_card`` with the service's
    persisted-row validation as the in-transaction transform, opening its own
    psycopg connection -- true independent workers, no shared process lock.
    READ COMMITTED ``FOR UPDATE`` makes a blocked writer re-read the newly
    locked row, so every serialized order must obey the linear chain: the
    final durable status is ``in_progress`` only if a ``ready`` write
    committed first, a late ``ready`` writer can never overwrite a committed
    ``in_progress``, and the burst leaves exactly one row.
    """

    card_id = database.create_card(card_payload(live_prefix, "transitions"))

    barrier = threading.Barrier(4)
    outcomes: dict = {}
    errors: dict = {}

    def transition_worker(index: int, target: CardStatus):
        try:
            barrier.wait(5.0)
            changes = {"status": target}
            persisted = repository.update_card(
                card_id,
                lambda row: service._validated_update(row, changes),
            )
            outcomes[index] = "accepted" if persisted is not None else "miss"
        except service.IllegalTransition:
            outcomes[index] = "rejected"
        except Exception as error:  # noqa: BLE001 - reported below
            errors[index] = error

    threads = [
        threading.Thread(target=transition_worker, args=(0, CardStatus.READY)),
        threading.Thread(target=transition_worker, args=(1, CardStatus.READY)),
        threading.Thread(target=transition_worker, args=(2, CardStatus.IN_PROGRESS)),
        threading.Thread(target=transition_worker, args=(3, CardStatus.IN_PROGRESS)),
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN)
        assert not thread.is_alive()

    assert errors == {}
    assert set(outcomes) == {0, 1, 2, 3}
    assert "miss" not in outcomes.values(), (
        "the card exists for the whole burst; a locked reader must see it"
    )

    ready_wins = outcomes[0] == "accepted" or outcomes[1] == "accepted"
    in_progress_wins = outcomes[2] == "accepted" or outcomes[3] == "accepted"

    assert ready_wins, "the first writer cannot be rejected against a spec row"

    stored = repository.get_card(card_id)

    assert stored is not None
    if in_progress_wins:
        assert stored["status"] == "in_progress"
    else:
        assert stored["status"] == "ready"
