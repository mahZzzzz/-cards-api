"""Manual check: model fallback inside llm.chat_completion.

Operator script, not part of the automated test suite. Nothing runs on import;
execute it directly:

    python scripts/check_llm.py

It needs GROQ_API_KEY and makes real API calls, first against an intentionally
invalid model to force the fallback path.
"""

import logging
import os
import sys
from pathlib import Path


MODELS_WITH_DEAD_PRIMARY = (
    "invalid-model-for-testing,"
    "openai/gpt-oss-20b"
)

MESSAGES = [
    {
        "role": "user",
        "content": "Reply with exactly: Fallback works",
    }
]


def add_project_root_to_path() -> None:
    """Make the top-level project modules importable when run as a script."""

    project_root = str(Path(__file__).resolve().parent.parent)

    if project_root not in sys.path:
        sys.path.insert(0, project_root)


def main() -> None:
    add_project_root_to_path()

    from llm import chat_completion

    # Show which model is being used
    logging.basicConfig(level=logging.INFO)

    # Simulate a failed primary model
    # This change affects only this Python process
    os.environ["GROQ_MODELS"] = MODELS_WITH_DEAD_PRIMARY

    response = chat_completion(
        messages=MESSAGES,
        temperature=0,
        max_completion_tokens=100,
    )

    print("\nModel used:", response.model)
    print("Response:", response.choices[0].message.content)


if __name__ == "__main__":
    main()
