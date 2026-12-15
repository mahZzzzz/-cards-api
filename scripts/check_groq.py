"""Manual check: break a sample PRD into draft cards using Groq directly.

This is an operator script, not part of the automated test suite. Nothing runs
on import; it only works when executed directly, for example:

    python scripts/check_groq.py

It needs GROQ_API_KEY in the environment or in a local .env file, and it makes
a real API call.
"""

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from groq import Groq


MODEL = "openai/gpt-oss-20b"

PRD_TEXT = """
Section 2.1 - User Authentication

Users must be able to log in using their
email address and password.

Invalid login attempts must display
an appropriate error message.
"""

SYSTEM_PROMPT = """
You are a PRD breakdown assistant.

Convert the provided PRD into small,
independently testable draft cards.

Return a JSON object with:
- cards: a list of cards
- ambiguities: a list of strings

Every card must contain:
- title
- goal
- acceptance_criteria (list of strings)
- dependencies (list of strings)
- prd_section
- possible_duplicate (boolean)

Use only requirements supported by the PRD.
Return only valid JSON.
"""


def add_project_root_to_path() -> None:
    """Make the top-level project modules importable when run as a script."""

    project_root = str(Path(__file__).resolve().parent.parent)

    if project_root not in sys.path:
        sys.path.insert(0, project_root)


def main() -> None:
    add_project_root_to_path()

    from schemas import Breakdown

    load_dotenv()

    api_key = os.getenv("GROQ_API_KEY")

    if not api_key:
        raise RuntimeError("GROQ_API_KEY is missing")

    client = Groq(api_key=api_key, timeout=30.0)

    response = client.chat.completions.create(
        model=MODEL,
        messages=[
            {
                "role": "system",
                "content": SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": PRD_TEXT,
            },
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )

    raw_result = json.loads(
        response.choices[0].message.content
    )

    breakdown = Breakdown.model_validate(raw_result)

    print("VALIDATION SUCCESSFUL!")
    print(
        json.dumps(
            breakdown.model_dump(),
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
