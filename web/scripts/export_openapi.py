"""Export the FastAPI OpenAPI document into the Vue workspace.

Run from the repository with the project virtual environment active:

    python web/scripts/export_openapi.py

The script imports the existing module-level FastAPI application and calls
``app.openapi()`` in memory. It never starts Uvicorn, never enters the ASGI
lifespan and never opens a database connection.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


WEB_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = WEB_ROOT.parent
OUTPUT_PATH = WEB_ROOT / "src" / "api" / "openapi.json"


def build_openapi_document() -> dict:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    from app.main import app

    return app.openapi()


def main() -> None:
    document = build_openapi_document()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
