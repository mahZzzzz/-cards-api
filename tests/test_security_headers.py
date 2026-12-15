import pytest
from fastapi.testclient import TestClient

from app.main import create_app, get_environment


DOCS_PATHS = ["/docs", "/redoc", "/openapi.json"]


def _app(environment: str):
    """Build an isolated app with a probe route for header assertions."""

    application = create_app(environment)

    @application.get("/probe")
    async def probe():
        return {"status": "ok"}

    return application


def _client(environment: str) -> TestClient:
    return TestClient(_app(environment))


EXPECTED_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


def test_default_environment_is_development(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)

    assert get_environment() == "development"


def test_configured_environment_is_read(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")

    assert get_environment() == "production"


@pytest.mark.parametrize("value", ["staging", "", "prod", "PRODUCTION "])
def test_invalid_app_env_is_rejected(value):
    with pytest.raises(RuntimeError):
        get_environment(value)


def test_production_disables_docs_routes():
    application = _app("production")

    assert application.docs_url is None
    assert application.redoc_url is None
    assert application.openapi_url is None

    client = TestClient(application)

    for path in DOCS_PATHS:
        assert client.get(path).status_code == 404


@pytest.mark.parametrize("environment", ["development", "test"])
def test_non_production_serves_docs(environment):
    application = _app(environment)

    assert application.docs_url == "/docs"
    assert application.redoc_url == "/redoc"
    assert application.openapi_url == "/openapi.json"

    client = TestClient(application)

    for path in DOCS_PATHS:
        assert client.get(path).status_code == 200


@pytest.mark.parametrize("environment", ["development", "test", "production"])
def test_api_responses_carry_security_headers(environment):
    response = _client(environment).get("/probe")

    assert response.status_code == 200

    for header, expected in EXPECTED_HEADERS.items():
        assert response.headers[header] == expected


def test_production_sets_restrictive_csp():
    response = _client("production").get("/probe")

    assert response.headers["Content-Security-Policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )


@pytest.mark.parametrize("environment", ["development", "test"])
def test_non_production_does_not_set_csp(environment):
    response = _client(environment).get("/docs")

    assert response.status_code == 200
    assert "Content-Security-Policy" not in response.headers


def test_production_error_responses_carry_security_headers():
    response = _client("production").get("/missing")

    assert response.status_code == 404

    for header, expected in EXPECTED_HEADERS.items():
        assert response.headers[header] == expected
