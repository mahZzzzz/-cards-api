"""Explicit, offline-safe SQLite to PostgreSQL data migration.

The package is never imported by application startup. It is invoked through
``python -m app.data_migration`` and keeps all PostgreSQL access behind an
injectable target so the plan, validation and verification logic can be tested
without a server or driver.
"""

from .engine import (
    MigrationReport,
    migrate,
    redact_database_url,
    validate_target_url,
)
from .spec import (
    CARD_COUNTER,
    COMMENT_COUNTER,
    EXPECTED_ALEMBIC_REVISION,
    TABLES,
    DataValidationError,
    MigrationError,
    MigrationVerificationError,
    SourceSnapshot,
    SourceValidationError,
    TargetConfigurationError,
    TargetNotEmptyError,
    TargetValidationError,
    TargetWriteError,
    UnsafeSourceError,
    planned_sequence_next_values,
    read_sqlite_snapshot,
)

__all__ = [
    "CARD_COUNTER",
    "COMMENT_COUNTER",
    "EXPECTED_ALEMBIC_REVISION",
    "TABLES",
    "DataValidationError",
    "MigrationError",
    "MigrationReport",
    "MigrationVerificationError",
    "SourceSnapshot",
    "SourceValidationError",
    "TargetConfigurationError",
    "TargetNotEmptyError",
    "TargetValidationError",
    "TargetWriteError",
    "UnsafeSourceError",
    "migrate",
    "planned_sequence_next_values",
    "read_sqlite_snapshot",
    "redact_database_url",
    "validate_target_url",
]
