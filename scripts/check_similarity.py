"""Manual check: embedding similarity ranking for duplicate card titles.

Operator script, not part of the automated test suite. Nothing runs on import;
execute it directly:

    python scripts/check_similarity.py

It loads the sentence-transformer model on first use, which may download
weights and needs no API key.
"""

import sys
from pathlib import Path


EXISTING_CARDS = [
    {
        "id": 1,
        "title": "Create a user login page",
    },
    {
        "id": 2,
        "title": "Add comments to cards",
    },
    {
        "id": 3,
        "title": "Implement task search",
    },
    {
        "id": 4,
        "title": "ساخت صفحه ورود کاربران",
    },
]

NEW_TITLE = "Create a user login page"


def add_project_root_to_path() -> None:
    """Make the top-level project modules importable when run as a script."""

    project_root = str(Path(__file__).resolve().parent.parent)

    if project_root not in sys.path:
        sys.path.insert(0, project_root)


def main() -> None:
    add_project_root_to_path()

    from embeddings import similar_cards

    matches = similar_cards(
        text=NEW_TITLE,
        existing_cards=EXISTING_CARDS,
        threshold=0.0,
    )

    print("\nSimilarity ranking:")

    for match in matches:
        print(
            f"{match['similarity']:.4f} | "
            f"ID: {match['id']} | "
            f"{match['title']}"
        )


if __name__ == "__main__":
    main()
