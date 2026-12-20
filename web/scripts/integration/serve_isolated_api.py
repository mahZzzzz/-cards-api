"""Start the real FastAPI app against the disposable smoke SQLite database.

The script verifies isolation before importing the application, disables
``.env`` loading, and refuses any non-loopback host or the repository's normal
API port.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from isolated_env import (  # noqa: E402
    disable_dotenv_loading,
    validate_isolated_database_env,
)

FORBIDDEN_PORTS = frozenset({8000, 5173, 5180, 5181})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def main() -> None:
    disable_dotenv_loading()
    db_path = validate_isolated_database_env(require_missing=False)

    host = os.environ.get("CARDS_SMOKE_API_HOST", "127.0.0.1").strip()
    port = int(os.environ.get("CARDS_SMOKE_API_PORT", "5191"))

    if host not in LOOPBACK_HOSTS:
        raise RuntimeError("Refusing to bind the smoke API to a non-loopback host.")
    if port in FORBIDDEN_PORTS or not (1024 <= port <= 65535):
        raise RuntimeError(
            "Refusing to start the smoke API on a non-isolated or invalid port."
        )

    print(
        f"[isolated-api] verified disposable SQLite path: {db_path}",
        flush=True,
    )
    print(
        "[isolated-api] override mechanism: child DATABASE_URL selects that "
        "SQLite file, APP_ENV=test, python-dotenv loading disabled, no "
        "PostgreSQL URL accepted",
        flush=True,
    )

    from app.main import app
    import uvicorn

    # Re-check after importing the application modules.
    import database

    config = database.get_database_config()
    if (
        config.backend != database.SQLITE_BACKEND
        or config.sqlite_path is None
        or config.sqlite_path.resolve() != db_path.resolve()
    ):
        raise RuntimeError("Post-import database isolation check failed.")

    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
