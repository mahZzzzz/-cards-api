"""M-4: blank or invisible-only input must be rejected.

Valid strings must be stored exactly as sent, with no stripping or
normalization, so Persian ZWNJ, diacritics and emojis survive intact.
"""

import pytest

import app.main as main_module


@pytest.fixture(autouse=True)
def reset_cards(admin_client):
    main_module.cards.clear()
    main_module.next_comment_id = 1
    yield
    main_module.cards.clear()


BLANK_ONLY_VALUES = [
    "",
    " ",
    "\t",
    "\n",
    " \t\r\n ",
    "\u200b",  # zero-width space
    "\u200c",  # ZWNJ alone
    "\u200d",  # ZWJ alone
    "\u00a0",  # non-breaking space
    "\u200b\u200c\u00a0",
    "\x00",  # control character
    "\u064e",  # combining mark alone (Arabic fatha)
]


def _create_card(client, title="A card"):
    response = client.post(
        "/cards",
        json={"title": title, "description": "description"},
    )
    return response


@pytest.mark.parametrize("title", BLANK_ONLY_VALUES)
def test_create_card_rejects_blank_title(admin_client, title):
    response = _create_card(admin_client, title)

    assert response.status_code == 422
    errors = response.json()["detail"]
    assert any(error["loc"] == ["body", "title"] for error in errors)


@pytest.mark.parametrize("title", BLANK_ONLY_VALUES)
def test_update_card_rejects_blank_title(admin_client, title):
    card_id = _create_card(admin_client).json()["id"]

    response = admin_client.patch(f"/cards/{card_id}", json={"title": title})

    assert response.status_code == 422
    assert admin_client.get(f"/cards/{card_id}").json()["title"] == "A card"


@pytest.mark.parametrize("text", BLANK_ONLY_VALUES)
def test_create_comment_rejects_blank_text(admin_client, text):
    card_id = _create_card(admin_client).json()["id"]

    response = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": text}
    )

    assert response.status_code == 422
    errors = response.json()["detail"]
    assert any(error["loc"] == ["body", "text"] for error in errors)


@pytest.mark.parametrize("assignee", BLANK_ONLY_VALUES)
def test_create_card_rejects_blank_assignee(admin_client, assignee):
    response = admin_client.post(
        "/cards",
        json={"title": "A card", "assignee": assignee},
    )

    assert response.status_code == 422
    errors = response.json()["detail"]
    assert any(error["loc"] == ["body", "assignee"] for error in errors)


@pytest.mark.parametrize("assignee", BLANK_ONLY_VALUES)
def test_update_card_rejects_blank_assignee(admin_client, assignee):
    card_id = _create_card(admin_client).json()["id"]

    response = admin_client.patch(
        f"/cards/{card_id}", json={"assignee": assignee}
    )

    assert response.status_code == 422
    assert admin_client.get(f"/cards/{card_id}").json()["assignee"] is None


def test_valid_persian_emoji_and_diacritics_are_preserved(admin_client):
    persian_title = "می\u200cروم به مدرسه"
    description = "مُحَمَّد 🎉 می\u200cروم"
    comment_text = "سلام دنیا 🎉 می\u200cروم"

    response = admin_client.post(
        "/cards", json={"title": persian_title, "description": description}
    )

    assert response.status_code == 201
    card = response.json()
    assert card["title"] == persian_title
    assert card["description"] == description

    response = admin_client.post(
        f"/cards/{card['id']}/comments", json={"text": comment_text}
    )

    assert response.status_code == 201
    assert response.json()["text"] == comment_text


def test_valid_unicode_assignee_is_preserved(admin_client):
    assignee = "علی 🎉 می\u200cروم"

    response = admin_client.post(
        "/cards", json={"title": "A card", "assignee": assignee}
    )

    assert response.status_code == 201
    assert response.json()["assignee"] == assignee
