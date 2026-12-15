"""Shared in-process card and comment cache.

The configured database — SQLite by default, PostgreSQL when ``DATABASE_URL``
selects it — is the source of truth. Since Batch D1–D5 no production path
reads this cache for a decision: card, comment and AI-context reads and
writes all go through the repository, and the routes only keep this mirror
write-through for the compatibility aliases in ``app/main.py``. The
counters here are per-process mirrors; the authoritative counters live in
the database ``counters`` table, which is why production code can never
allocate a stale ID from them. Retiring this mirror is an open cleanup
(architecture.md §5).

Concurrency contract: database-backed routes run on the threadpool, so the
event loop no longer serialises their cache mutations. Every compound
check-then-act sequence (validate, persist, publish) holds ``lock`` for its
whole section, which restores the previous total ordering, and every
iteration over the stores goes through the snapshot helpers. The event-loop
thread must never take ``lock`` or touch the stores directly: writers hold
it across a database round-trip, so waiting for it on the loop would
reintroduce exactly the blocking this avoids.
"""

import threading

import database
from app.models import CardRead, CommentRead


# Temporary in-memory storage
comments: dict[int, CommentRead] = {}

# Guards compound mutations of, and every iteration over, the stores and
# counters below. Re-entrant so service helpers can nest inside a caller's
# critical section. Single atomic dict lookups (``cards.get``) stay safe
# under the GIL without it.
lock = threading.RLock()


class _CardsDict(dict):
    def clear(self):
        super().clear()
        comments.clear()
        global next_comment_id
        next_comment_id = 1


cards: _CardsDict = _CardsDict()
next_card_id = 1
next_comment_id = 1


def reload():
    """Replace the in-memory cache with persisted cards and comments.

    Returns the persisted next card and comment IDs so callers can keep
    their compatibility aliases in sync.
    """

    global next_card_id, next_comment_id

    stored_cards = database.load_cards()
    stored_comments = database.load_comments()

    cards.clear()
    comments.clear()

    for row in stored_cards:
        card = CardRead.model_validate(row)
        cards[card.id] = card

    for row in stored_comments:
        comment = CommentRead.model_validate(row)
        comments[comment.id] = comment

    next_card_id, next_comment_id = database.get_next_ids()

    return next_card_id, next_comment_id


def snapshot_cards() -> list[CardRead]:
    """Return a detached list of the cached cards, taken under the lock.

    Callers on any thread may iterate the result safely while writers
    mutate the store.
    """

    with lock:
        return list(cards.values())


def snapshot_comments() -> list[CommentRead]:
    """Return a detached list of the cached comments, taken under the lock."""

    with lock:
        return list(comments.values())
