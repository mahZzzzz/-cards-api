"""Alembic environment for the SQLite schema baseline.

This step intentionally supports only file-backed SQLite databases. A
PostgreSQL URL is rejected before any engine is created, so running Alembic
cannot open a PostgreSQL connection yet.
"""

import os
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url

config = context.config

# Autogenerate needs ORM metadata, which this project does not use. The
# baseline revision is hand-written to match database.initialize_database().
target_metadata = None

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_DATABASE = (PROJECT_ROOT / "cards.db").resolve()


def _configured_url() -> str:
    overrides = context.get_x_argument(as_dictionary=True)
    url = (
        overrides.get("db_url")
        or config.get_main_option("sqlalchemy.url")
        or os.environ.get("DATABASE_URL", "")
    ).strip()

    if not url:
        raise RuntimeError(
            "No database URL configured for Alembic. Pass "
            "-x db_url=sqlite:///temporary.db or set sqlalchemy.url in "
            "alembic.ini."
        )

    parsed = make_url(url)
    backend = parsed.get_backend_name()

    if backend != "sqlite":
        raise RuntimeError(
            "Alembic in this step supports file-backed SQLite databases "
            f"only; got backend {backend!r}. PostgreSQL migrations are a "
            "later step."
        )

    if not parsed.database or parsed.database == ":memory:":
        raise RuntimeError(
            "Alembic requires a file-backed SQLite database, not an "
            "in-memory one."
        )

    if Path(parsed.database).resolve() == PROJECT_DATABASE:
        raise RuntimeError(
            "Refusing to run Alembic against the project's real cards.db. "
            "Use a temporary or disposable database path."
        )

    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_configured_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(
        _configured_url(),
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
