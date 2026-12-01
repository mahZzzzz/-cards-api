
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app, cards
from app.models import CommentRead


@pytest.fixture(autouse=True)
def reset_cards():
    cards.clear()
    yield
    cards.clear()


client = None


@pytest.fixture(autouse=True)
def authenticated_client(admin_token):
    global client
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {admin_token}"
    yield client


def test_add_comment_to_card(seeded_users):

    # Create a card
    response = client.post(
        "/cards",
        json={
            "title": "Build Login",
            "description": "Implement authentication"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    # Add a comment
    response = client.post(
        f"/cards/{card_id}/comments",
        json={
            "author": "Test User",
            "text": "Please add input validation."
        }
    )

    assert response.status_code == 201

    comment = response.json()

    assert comment["author"] == seeded_users["admin"]["username"]
    assert comment["text"] == "Please add input validation."


def test_comment_author_cannot_be_spoofed(seeded_users):

    response = client.post(
        "/cards",
        json={
            "title": "Author spoofing",
            "description": "Comment author must come from the session"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    response = client.post(
        f"/cards/{card_id}/comments",
        json={
            "author": "Victim User",
            "text": "Spoofed comment"
        }
    )

    assert response.status_code == 201
    assert response.json()["author"] == seeded_users["admin"]["username"]

    stored = client.get(f"/cards/{card_id}/comments").json()
    assert [comment["author"] for comment in stored] == [
        seeded_users["admin"]["username"]
    ]


def test_cannot_comment_on_nonexistent_card():

    response = client.post(
        "/cards/999999/comments",
        json={
            "author": "Test User",
            "text": "This card does not exist."
        }
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Card not found"


def test_list_card_comments(seeded_users):

    # Create a card
    response = client.post(
        "/cards",
        json={
            "title": "Build Login",
            "description": "Implement authentication"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    # Add a comment
    response = client.post(
        f"/cards/{card_id}/comments",
        json={
            "author": "Test User",
            "text": "Please add input validation."
        }
    )

    assert response.status_code == 201

    # Retrieve comments
    response = client.get(f"/cards/{card_id}/comments")

    assert response.status_code == 200

    comments = response.json()

    assert len(comments) == 1
    assert comments[0]["author"] == seeded_users["admin"]["username"]
    assert comments[0]["text"] == "Please add input validation."


@pytest.mark.parametrize(
    "payload",
    [
        {"author": "Test User", "text": ""},
        {"text": ""},
    ],
)
def test_reject_invalid_comment(payload):

    response = client.post(
        "/cards",
        json={
            "title": "Test Card",
            "description": "Testing comment validation"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    response = client.post(
        f"/cards/{card_id}/comments",
        json=payload
    )

    assert response.status_code == 422

    
def test_assign_card_to_user():

    # Create a card
    response = client.post(
        "/cards",
        json={
            "title": "Implement Login",
            "description": "Build authentication"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    # Assign the card to a user
    response = client.patch(
        f"/cards/{card_id}",
        json={"assignee": "Alex"}
    )

    assert response.status_code == 200
    assert response.json()["assignee"] == "Alex"

    # Verify the assignment is saved
    response = client.get(f"/cards/{card_id}")

    assert response.status_code == 200
    assert response.json()["assignee"] == "Alex"



def test_change_card_assignee():

    response = client.post(
        "/cards",
        json={
            "title": "Implement Login",
            "description": "Build authentication"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    # Assign to Alex
    response = client.patch(
        f"/cards/{card_id}",
        json={"assignee": "Alex"}
    )

    assert response.status_code == 200
    assert response.json()["assignee"] == "Alex"

    # Change assignee to Sara
    response = client.patch(
        f"/cards/{card_id}",
        json={"assignee": "Sara"}
    )

    assert response.status_code == 200
    assert response.json()["assignee"] == "Sara"


def test_remove_card_assignee():

    response = client.post(
        "/cards",
        json={
            "title": "Implement Login",
            "description": "Build authentication"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    # Assign the card
    response = client.patch(
        f"/cards/{card_id}",
        json={"assignee": "Alex"}
    )

    assert response.status_code == 200
    assert response.json()["assignee"] == "Alex"

    # Remove the assignee
    response = client.patch(
        f"/cards/{card_id}",
        json={"assignee": None}
    )

    assert response.status_code == 200
    assert response.json()["assignee"] is None

    # Verify the change was saved
    response = client.get(f"/cards/{card_id}")

    assert response.status_code == 200
    assert response.json()["assignee"] is None


@pytest.mark.parametrize("assignee", ["", "   "])
def test_reject_invalid_assignee(assignee):

    response = client.post(
        "/cards",
        json={
            "title": "Test Assignment",
            "description": "Test invalid assignee"
        }
    )

    assert response.status_code == 201
    card_id = response.json()["id"]

    response = client.patch(
        f"/cards/{card_id}",
        json={"assignee": assignee}
    )

    assert response.status_code == 422


def test_create_card_with_assignee():

    response = client.post(
        "/cards",
        json={
            "title": "Assigned on creation",
            "description": "Assignee supplied with the create request",
            "assignee": "Alex",
        },
    )

    assert response.status_code == 201

    card = response.json()
    assert card["assignee"] == "Alex"
    assert card["status"] == "spec"

    # Verify the assignment was stored with the new card.
    response = client.get(f"/cards/{card['id']}")

    assert response.status_code == 200
    assert response.json()["assignee"] == "Alex"


@pytest.mark.parametrize("assignee", ["", "   "])
def test_reject_invalid_assignee_on_create(assignee):

    before = client.get("/cards").json()

    response = client.post(
        "/cards",
        json={
            "title": "Invalid assignee on create",
            "assignee": assignee,
        },
    )

    assert response.status_code == 422
    assert client.get("/cards").json() == before


def _create_card(title="Size limit card"):
    response = client.post(
        "/cards",
        json={"title": title, "description": "Input size validation"},
    )
    assert response.status_code == 201
    return response.json()["id"]


def test_comment_text_at_limit_is_accepted_and_preserved():
    card_id = _create_card()
    text = "م" * 5000

    response = client.post(f"/cards/{card_id}/comments", json={"text": text})

    assert response.status_code == 201
    assert response.json()["text"] == text
    stored = client.get(f"/cards/{card_id}/comments").json()
    assert stored[0]["text"] == text


def test_comment_text_over_limit_is_rejected():
    card_id = _create_card()
    text = "م" * 5001

    response = client.post(f"/cards/{card_id}/comments", json={"text": text})

    assert response.status_code == 422
    assert client.get(f"/cards/{card_id}/comments").json() == []


def test_stored_comment_author_at_limit_is_valid():
    comment = CommentRead(
        id=1,
        card_id=1,
        author="م" * 100,
        text="valid",
    )

    assert comment.author == "م" * 100


def test_stored_comment_author_over_limit_is_rejected():
    with pytest.raises(ValidationError):
        CommentRead(id=1, card_id=1, author="م" * 101, text="invalid")


def test_assignee_at_limit_is_accepted_on_create_and_update():
    assignee = "م" * 100

    response = client.post(
        "/cards",
        json={
            "title": "Assignee at limit",
            "description": "Boundary check",
            "assignee": assignee,
        },
    )

    assert response.status_code == 201
    card_id = response.json()["id"]
    assert response.json()["assignee"] == assignee

    response = client.patch(f"/cards/{card_id}", json={"assignee": assignee})

    assert response.status_code == 200
    assert response.json()["assignee"] == assignee


def test_assignee_over_limit_is_rejected_on_create_and_update():
    assignee = "م" * 101
    card_id = _create_card("Assignee over limit")

    response = client.post(
        "/cards",
        json={
            "title": "Assignee over limit on create",
            "description": "Boundary check",
            "assignee": assignee,
        },
    )
    assert response.status_code == 422

    response = client.patch(f"/cards/{card_id}", json={"assignee": assignee})

    assert response.status_code == 422
