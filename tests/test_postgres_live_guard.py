"""Offline checks for the live PostgreSQL harness guards.

These tests never open a PostgreSQL connection and belong to the ordinary
SQLite suite. They prove that the live suite can only be enabled explicitly
and can only target the disposable ``cards_api_test`` database.
"""

from __future__ import annotations

import pytest

import database
import test_postgres_live as live


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user@127.0.0.1:5432/cards_api_test",
        "postgresql+psycopg://user@127.0.0.1/cards_api_test",
        "postgres://user@localhost:5432/cards_api_test?sslmode=disable",
        "postgresql:///cards_api_test",
    ],
)
def test_live_url_guard_accepts_only_the_disposable_database(url):
    assert live.validate_live_url(url) == "cards_api_test"


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///cards.db",
        "sqlite:///C:/Users/Asus/Desktop/cards-api/cards.db",
        "postgresql://user@localhost/cards",
        "postgresql://user@localhost/postgres",
        "postgresql://user@localhost/cards_api_test_extra",
        "postgresql://user@localhost/cards_api_test/other",
        "postgresql://user@localhost/",
        "",
    ],
)
def test_live_url_guard_rejects_every_other_target(url):
    with pytest.raises(ValueError):
        live.validate_live_url(url)


def test_live_url_guard_never_echoes_credentials():
    with pytest.raises(ValueError) as error:
        live.validate_live_url(
            "postgresql://user:topsecret@localhost/cards"
        )

    message = str(error.value)

    assert "topsecret" not in message
    assert "postgresql://" not in message
    assert live.REQUIRED_DATABASE in message


def test_live_url_guard_rejects_invalid_postgres_urls_without_echoing():
    with pytest.raises(ValueError) as error:
        live.validate_live_url(
            "postgresql://user:topsecret@localhost:notaport/cards_api_test"
        )

    message = str(error.value)

    assert "topsecret" not in message
    assert "notaport" not in message


def test_live_tests_skip_without_explicit_opt_in():
    reason = live.skip_reason(
        "postgresql://user@localhost/cards_api_test",
        False,
        True,
    )

    assert reason is not None
    assert database.ALLOW_POSTGRES_IN_TESTS_ENV in reason


def test_live_tests_skip_without_a_configured_url():
    reason = live.skip_reason("", True, True)

    assert reason is not None
    assert live.POSTGRES_TEST_URL_ENV in reason


def test_live_tests_skip_without_the_psycopg_driver():
    reason = live.skip_reason(
        "postgresql://user@localhost/cards_api_test",
        True,
        False,
    )

    assert reason is not None
    assert "psycopg" in reason


def test_live_tests_run_only_with_all_requirements():
    assert (
        live.skip_reason(
            "postgresql://user@localhost/cards_api_test",
            True,
            True,
        )
        is None
    )


def test_configured_url_prefers_the_dedicated_test_variable():
    environ = {
        live.POSTGRES_TEST_URL_ENV: "postgresql://test/cards_api_test",
        "DATABASE_URL": "sqlite:///cards.db",
    }

    assert live.configured_url(environ) == "postgresql://test/cards_api_test"
    assert live.configured_url({}) == ""
    assert live.configured_url({"DATABASE_URL": "  "}) == ""


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", True),
        ("true", True),
        ("YES", True),
        ("on", True),
        ("", False),
        ("0", False),
        ("no", False),
    ],
)
def test_opt_in_requires_an_affirmative_value(value, expected):
    environ = {database.ALLOW_POSTGRES_IN_TESTS_ENV: value}

    assert live.opted_in(environ) is expected


def test_guard_helpers_never_open_a_postgres_connection():
    # Importing and validating a URL is inert; these helpers never select a
    # backend or open a connection.
    assert live.configured_url({}) == ""
    assert live.database_name(
        "postgresql://user@host/cards_api_test"
    ) == "cards_api_test"
