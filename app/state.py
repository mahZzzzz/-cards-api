"""Shared in-memory card and comment cache.

SQLite remains the source of truth; this cache is hydrated at startup and
kept in sync by the routes. It assumes a single API process and is an
interim step before the Cards/Repository refactor, so the semantics match
the previous module-level state in ``app/main.py`` exactly.

Counters live here so production code never reads a stale copy of them.
"""

import database
from app.models import CardRead, CommentRead


# Temporary in-memory storage
comments: dict[int, CommentRead] = {}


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
