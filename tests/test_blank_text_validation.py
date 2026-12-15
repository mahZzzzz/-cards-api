"""M-4: blank or invisible-only input must be rejected.

Valid strings must be stored exactly as sent, with no stripping or
normalization, so Persian ZWNJ, diacritics and emojis survive intact.
"""

import pytest

import app.main as main_module
from app.models import _has_meaningful_text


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

# Finding N-4: characters that Unicode classifies as a letter or a symbol, but
# that render as nothing. A category-only visibility test accepts them, so an
# "invisible-only" title, comment or assignee is stored as if it were text.
N4_INVISIBLE_ONLY_VALUES = [
    "\u3164",  # HANGUL FILLER (Lo, default-ignorable)
    "\uffa0",  # HALFWIDTH HANGUL FILLER (Lo, default-ignorable)
    "\u2800",  # BRAILLE PATTERN BLANK (So, empty cell)
    "\u3164\u2800",  # two invisible characters, no visible text
    " \u3164 ",  # padded with ordinary whitespace
    "\u2800\u200b\u00a0",  # blank cell plus zero-width and non-breaking space
    "\u3164\u200c\u200d\u2800",
]

BLANK_ONLY_VALUES += N4_INVISIBLE_ONLY_VALUES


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


# ---------------------------------------------------------------------------
# Finding N-4: characters that Unicode calls a letter or a symbol but that
# render as nothing must not count as meaningful text, while genuinely visible
# Unicode (Persian, ZWNJ inside words, real Braille cells) must keep working
# and be stored exactly as sent.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", N4_INVISIBLE_ONLY_VALUES)
def test_invisible_only_strings_are_not_meaningful_text(value):
    assert _has_meaningful_text(value) is False


@pytest.mark.parametrize(
    "value",
    [
        "می\u200cروم",  # Persian with a real ZWNJ half-space
        "⠓⠑⠇⠇⠕",  # Braille letters, not the blank cell
        "برنامه\u200cنویس ⠏",
        "A\u3164B",  # invisible filler between two visible letters
        "\u2800 done",  # blank cell plus a real word
        "🎉",
        "12345",
    ],
)
def test_meaningful_unicode_is_recognized(value):
    assert _has_meaningful_text(value) is True


def test_braille_and_half_space_text_is_stored_unchanged(admin_client):
    title = "⠓⠑⠇⠇⠕ می\u200cروم"
    description = "برنامه\u200cنویس ⠏ مُحَمَّد"
    comment_text = "⠁⠃ متن \u2800 واقعی"
    assignee = "Ali \u2800 ✅"

    created = admin_client.post(
        "/cards",
        json={
            "title": title,
            "description": description,
            "assignee": assignee,
        },
    )

    assert created.status_code == 201
    card = created.json()

    # Nothing may be stripped, folded or normalized on the way in.
    assert card["title"] == title
    assert card["description"] == description
    assert card["assignee"] == assignee

    comment = admin_client.post(
        f"/cards/{card['id']}/comments", json={"text": comment_text}
    )

    assert comment.status_code == 201
    assert comment.json()["text"] == comment_text

    stored = admin_client.get(f"/cards/{card['id']}").json()
    assert stored["title"] == title

    assert admin_client.patch(
        f"/cards/{card['id']}", json={"title": title}
    ).status_code == 200


def test_invisible_character_inside_meaningful_text_survives(admin_client):
    title = "کار\u3164بر"

    created = admin_client.post("/cards", json={"title": title})

    assert created.status_code == 201
    assert created.json()["title"] == title
    assert admin_client.get(f"/cards/{created.json()['id']}").json()[
        "title"
    ] == title
