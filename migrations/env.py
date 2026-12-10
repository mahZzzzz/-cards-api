"""Alembic environment for SQLite online migrations and PostgreSQL SQL.

SQLite remains the supported online migration target and keeps the batch
rendering used by its schema-parity tests. PostgreSQL is supported for offline
SQL generation in this step. Online PostgreSQL migrations stay disabled until
the runtime SQL paths, concurrency work, and a real-server verification are
complete.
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

SQLITE_BACKEND = "sqlite"
POSTGRESQL_BACKEND = "postgresql"

POSTGRES_DRIVERS = frozenset(
    {
        "postgresql",
        "postgresql+psycopg",
        "postgresql+psycopg2",
    }
)


def _normalise_url(url: str) -> str:
    """Accept the short postgres:// scheme used by some deployments."""

    if url.casefold().startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]

    return url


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

    url = _normalise_url(url)
    parsed = make_url(url)
    backend = parsed.get_backend_name()

    if backend == SQLITE_BACKEND:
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

    if backend == POSTGRESQL_BACKEND:
        if parsed.drivername not in POSTGRES_DRIVERS:
            raise RuntimeError(
                "Alembic supports the psycopg and psycopg2 PostgreSQL "
                f"drivers; got {parsed.drivername!r}."
            )

        if not parsed.database:
            raise RuntimeError(
                "Alembic PostgreSQL URLs must include a database name."
            )

        return url

    raise RuntimeError(
        "Alembic supports SQLite and PostgreSQL URLs; "
        f"got backend {backend!r}."
    )


def run_migrations_offline() -> None:
    url = _configured_url()
    backend = make_url(url).get_backend_name()

    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        # Batch ALTER rendering is a SQLite requirement. PostgreSQL should
        # receive ordinary DDL.
        render_as_batch=backend == SQLITE_BACKEND,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = _configured_url()
    backend = make_url(url).get_backend_name()

    if backend == POSTGRESQL_BACKEND:
        raise RuntimeError(
            "Online PostgreSQL migrations are disabled in this step. "
            "Generate and review offline SQL with: alembic -x "
            "db_url=postgresql+psycopg://user@host/database upgrade head --sql"
        )

    connectable = create_engine(
        url,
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
