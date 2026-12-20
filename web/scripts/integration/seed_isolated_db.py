"""Create and seed the disposable SQLite database for the smoke harness.

This script only writes synthetic test users, cards and one comment into a new
temporary database outside the repository. It refuses to run against any
existing file or database configuration.
"""

from __future__ import annotations

from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from isolated_env import (  # noqa: E402
    disable_dotenv_loading,
    validate_isolated_database_env,
)


SYNTHETIC_USERS = (
    ("smoke-admin", "smoke-admin-pass-123", "admin"),
    ("smoke-member", "smoke-member-pass-123", "member"),
    ("smoke-agent", "smoke-agent-pass-123", "agent"),
)

SYNTHETIC_CARDS = (
    {
        "title": "کارت دود آزمایشی",
        "description": "توضیح فارسی آزمایشی",
        "status": "spec",
        "assignee": None,
        "assignee_id": None,
    },
    {
        "title": "Smoke Ready Card",
        "description": "Synthetic ready card",
        "status": "ready",
        "assignee": "Smoke Legacy Person",
        "assignee_id": None,
    },
    {
        "title": "Smoke Member Card",
        "description": "Synthetic card assigned to the member",
        "status": "in_progress",
        "assignee": None,
        "assignee_id": 2,
    },
    {
        "title": "Smoke Review Card",
        "description": "Synthetic review card",
        "status": "review",
        "assignee": None,
        "assignee_id": None,
    },
    {
        "title": "Smoke Done Card",
        "description": "Synthetic completed card",
        "status": "done",
        "assignee": None,
        "assignee_id": None,
    },
    {
        "title": "Smoke Admin Card",
        "description": "Synthetic card assigned to the admin",
        "status": "spec",
        "assignee": None,
        "assignee_id": 1,
    },
)


def main() -> None:
    add_repo_root = Path(__file__).resolve().parents[3]
    if str(add_repo_root) not in sys.path:
        sys.path.insert(0, str(add_repo_root))

    disable_dotenv_loading()
    db_path = validate_isolated_database_env(require_missing=True)

    import database
    from app import auth

    database.initialize_database()

    created_at = "2026-12-20T00:00:00+00:00"

    for username, password, role in SYNTHETIC_USERS:
        user_id = database.create_user(
            username,
            auth.hash_password(password),
            role,
            created_at,
        )
        expected_id = {
            "smoke-admin": 1,
            "smoke-member": 2,
            "smoke-agent": 3,
        }[username]
        if user_id != expected_id:
            raise RuntimeError(
                f"Unexpected synthetic user id {user_id} for {username}."
            )

    for card in SYNTHETIC_CARDS:
        card_id = database.create_card(card)
        if card_id is None:
            raise RuntimeError("Failed to seed a synthetic card.")

    comment_id = database.create_comment(
        {
            "card_id": 1,
            "author": "smoke-member",
            "text": "نظر آزمایشی",
        }
    )
    if comment_id is None:
        raise RuntimeError("Failed to seed the synthetic comment.")

    print(
        "[isolated-seed] seeded 3 synthetic users, "
        f"{len(SYNTHETIC_CARDS)} synthetic cards and 1 synthetic comment into "
        f"{db_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
