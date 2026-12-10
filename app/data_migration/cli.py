"""Command-line entry point for the SQLite to PostgreSQL data migration.

The command is deliberately separate from application startup. It is only
invoked by an operator and always opens the source SQLite file read-only.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from .engine import (
    TARGET_SCHEMES,
    migrate,
    validate_target_url,
)
from .postgres import open_target
from .spec import MigrationError

EPILOG = """\
Examples:
  # Offline dry run: validates the source and the target URL only.
  python -m app.data_migration --source backup.db \\
      --target-url postgresql://user@host/cards --dry-run

  # Dry run that also verifies the target schema and emptiness.
  python -m app.data_migration --source backup.db \\
      --target-url postgresql://user@host/cards --dry-run --check-target

  # Commit the migration. The target must be an empty Alembic head.
  python -m app.data_migration --source backup.db \\
      --target-url postgresql://user@host/cards

The command never runs automatically, never writes to the source SQLite file,
and refuses the project's real cards.db. Passwords and query parameters are
removed from all output.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.data_migration",
        description=(
            "Copy the cards SQLite database into an Alembic-prepared "
            "PostgreSQL database."
        ),
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--source",
        required=True,
        metavar="PATH",
        help=(
            "SQLite source file. It is opened read-only and the project's "
            "cards.db is refused."
        ),
    )
    parser.add_argument(
        "--target-url",
        required=True,
        metavar="URL",
        help=(
            "PostgreSQL target URL. Supported schemes: "
            + ", ".join(sorted(TARGET_SCHEMES))
            + ". Credentials are redacted from output."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Validate the source and report what would be migrated without "
            "writing to either database."
        ),
    )
    parser.add_argument(
        "--check-target",
        action="store_true",
        help=(
            "With --dry-run, connect to PostgreSQL to check the Alembic "
            "revision, schema and emptiness. Requires psycopg and a server."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    target = None

    try:
        validate_target_url(args.target_url)

        if not args.dry_run or args.check_target:
            target = open_target(args.target_url)

        report = migrate(
            args.source,
            target,
            dry_run=args.dry_run,
        )
        print(report.to_text())
        return 0
    except MigrationError as error:
        print(f"Migration aborted: {error}", file=sys.stderr)
        return 2
    except Exception as error:  # pragma: no cover - unexpected adapter bug
        print(
            "Migration failed with an unexpected "
            f"{type(error).__name__}; nothing was committed.",
            file=sys.stderr,
        )
        return 2
    finally:
        if target is not None:
            target.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
