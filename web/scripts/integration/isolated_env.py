"""Safety guards for the isolated real-FastAPI smoke harness.

These helpers are used only by the disposable local smoke scripts. They never
modify the backend application; they verify that the process is pointed at a
brand-new SQLite file outside the repository and that ``.env`` loading is
disabled before any backend module imports.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def add_repo_root_to_path() -> Path:
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    return repo_root


def disable_dotenv_loading() -> None:
    """Prevent python-dotenv from reading the repository's real ``.env``."""

    import dotenv

    dotenv.load_dotenv = lambda *args, **kwargs: False


def _normalized(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path.resolve())))


def _is_within(child: Path, parent: Path) -> bool:
    child_text = _normalized(child)
    parent_text = _normalized(parent)
    try:
        return os.path.commonpath([child_text, parent_text]) == parent_text
    except ValueError:
        return False


def validate_isolated_database_env(*, require_missing: bool) -> Path:
    """Verify and return the disposable SQLite path for this smoke run."""

    repo_root = add_repo_root_to_path()

    raw_db_path = os.environ.get("CARDS_SMOKE_DB_PATH", "").strip()
    raw_temp_root = os.environ.get("CARDS_SMOKE_TEMP_ROOT", "").strip()

    if not raw_db_path or not raw_temp_root:
        raise RuntimeError(
            "CARDS_SMOKE_DB_PATH and CARDS_SMOKE_TEMP_ROOT are required for "
            "the isolated smoke harness."
        )

    expected_path = Path(raw_db_path).resolve()
    temp_root = Path(raw_temp_root).resolve()

    if not temp_root.name.startswith("cards-real-api-smoke-"):
        raise RuntimeError(
            "Refusing to run: temporary root name is not an isolated smoke "
            "directory."
        )

    if _normalized(expected_path.parent) != _normalized(temp_root):
        raise RuntimeError(
            "Refusing to run: smoke database must be a direct child of the "
            "disposable temporary root."
        )

    if expected_path.name != "smoke-cards.db":
        raise RuntimeError(
            "Refusing to run: smoke database must use the disposable "
            "'smoke-cards.db' filename."
        )

    if _is_within(expected_path, repo_root) or _is_within(temp_root, repo_root):
        raise RuntimeError(
            "Refusing to run: the disposable smoke database must be outside "
            "the repository."
        )

    if require_missing and expected_path.exists():
        raise RuntimeError(
            "Refusing to run: the isolated smoke database must be newly "
            "created."
        )

    if not require_missing and not expected_path.is_file():
        raise RuntimeError(
            "Refusing to start: the seeded isolated smoke database is missing."
        )

    if os.environ.get("APP_ENV") != "test":
        raise RuntimeError("Refusing to run: APP_ENV must be set to 'test'.")

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url.casefold().startswith("sqlite:///") or (
        "postgres" in database_url.casefold()
    ):
        raise RuntimeError(
            "Refusing to run: DATABASE_URL must explicitly select SQLite."
        )

    import database

    config = database.get_database_config()

    if config.backend != database.SQLITE_BACKEND:
        raise RuntimeError(
            "Refusing to run: configured database backend is not SQLite."
        )

    if config.sqlite_path is None:
        raise RuntimeError(
            "Refusing to run: configured SQLite path could not be resolved."
        )

    if _normalized(config.sqlite_path) != _normalized(expected_path):
        raise RuntimeError(
            "Refusing to run: DATABASE_URL does not resolve to the expected "
            "isolated smoke database path."
        )

    # Belt-and-suspenders: even if something later cleared DATABASE_URL, the
    # module-level default would still be this disposable file, never the
    # repository's real cards.db.
    database.DB_PATH = expected_path

    return expected_path
