"""Step 2 refactor: card and comment persistence lives in the repository.

These tests lock the SQLite behaviour that the extraction must preserve:
counter advancement, upsert semantics, ordering, and the comment cascade in
a single delete transaction.
"""

import database
from app.cards import repository


def card(card_id: int, title: str = "Repository card") -> dict:
    return {
        "id": card_id,
        "title": title,
        "description": "Stored by the repository",
        "status": "spec",
        "assignee": None,
        "assignee_id": None,
    }


def test_create_card_persists_and_advances_counter():
    repository.create_card(card(1, "First card"))

    assert repository.load_cards() == [card(1, "First card")]
    assert repository.get_next_ids() == (2, 1)


def test_save_card_updates_without_advancing_counter():
    repository.create_card(card(1))

    repository.save_card(
        {
            **card(1, "Updated title"),
            "status": "ready",
            "assignee": "Alex",
        }
    )

    stored = repository.load_cards()
    assert len(stored) == 1
    assert stored[0]["title"] == "Updated title"
    assert stored[0]["status"] == "ready"
    assert stored[0]["assignee"] == "Alex"
    assert repository.get_next_ids() == (2, 1)


def test_delete_card_cascades_comments_in_one_call():
    repository.create_card(card(1))
    repository.create_comment(
        {"id": 1, "card_id": 1, "author": "Sam", "text": "First."}
    )
    repository.create_comment(
        {"id": 2, "card_id": 1, "author": "Sam", "text": "Second."}
    )

    assert repository.delete_card(1) is True

    assert repository.load_cards() == []
    assert repository.load_comments() == []
    # Deleting never rewinds counters, so IDs are not reused.
    assert repository.get_next_ids() == (2, 3)


def test_delete_missing_card_returns_false():
    assert repository.delete_card(999) is False


def test_comments_are_loaded_in_id_order():
    repository.create_card(card(1))
    repository.create_comment(
        {"id": 2, "card_id": 1, "author": "Sam", "text": "Later."}
    )
    repository.create_comment(
        {"id": 1, "card_id": 1, "author": "Sam", "text": "Earlier."}
    )

    assert [row["id"] for row in repository.load_comments()] == [1, 2]


def test_repository_reads_the_current_database_path(tmp_path, monkeypatch):
    db_path = tmp_path / "repository.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)

    database.initialize_database()
    repository.create_card(card(1))

    assert db_path.is_file()

    connection = database.get_connection()
    try:
        stored = connection.execute(
            "SELECT title FROM cards WHERE id = 1"
        ).fetchone()
    finally:
        connection.close()

    assert stored["title"] == "Repository card"


def test_database_wrappers_delegate_to_the_repository(monkeypatch):
    calls = []

    monkeypatch.setattr(
        repository,
        "create_card",
        lambda payload: calls.append(payload),
    )

    database.create_card(card(1))

    assert calls == [card(1)]
