"""Manual check: instructor-based structured card extraction through Groq.

Operator script, not part of the automated test suite. Nothing runs on import;
execute it directly:

    python scripts/check_instructor.py

It needs GROQ_API_KEY in the environment or in a local .env file, and it makes
a real API call.
"""

import os

import instructor
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel


MODEL = "openai/gpt-oss-20b"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"

USER_PROMPT = (
    "Create one task card for implementing "
    "a login page. Return a JSON object."
)


class TestCard(BaseModel):
    title: str
    goal: str


def main() -> None:
    load_dotenv()

    client = instructor.from_openai(
        OpenAI(
            api_key=os.environ["GROQ_API_KEY"],
            base_url=GROQ_BASE_URL,
            timeout=90.0,
        ),
        mode=instructor.Mode.JSON,
    )

    card = client.chat.completions.create(
        model=MODEL,
        response_model=TestCard,
        max_retries=2,
        messages=[
            {
                "role": "user",
                "content": USER_PROMPT,
            }
        ],
        temperature=0,
    )

    print("VALIDATION SUCCESSFUL!")
    print(card.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
