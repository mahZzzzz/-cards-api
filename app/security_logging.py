"""Structured security audit events for the Cards API.

Only safe metadata is recorded. Callers must never pass passwords, password
hashes, bearer tokens, session identifiers, API keys, request bodies, query
strings, document contents, or raw exception messages to this module.
"""

import json
import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger("cards.security")

MAX_FIELD_LENGTH = 64
MAX_METADATA_FIELDS = 8

_SECURITY_HANDLER_ATTR = "_cards_security_handler"

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def configure_security_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure the audit logger for normal application startup.

    The logger is independent of the root logger so INFO-level audit events
    are emitted even when the root logger stays at its default WARNING level.
    The dedicated handler writes message-only output because every message is
    already a sanitized JSON payload, and the guard keeps repeated startup
    from installing duplicate handlers.
    """

    logger.setLevel(level)

    installed = any(
        getattr(handler, _SECURITY_HANDLER_ATTR, False)
        for handler in logger.handlers
    )

    if not installed:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        setattr(handler, _SECURITY_HANDLER_ATTR, True)
        logger.addHandler(handler)

    return logger



def _clean(value, max_length=MAX_FIELD_LENGTH) -> str:
    """Strip control characters and bound length to prevent log injection."""

    text = _CONTROL_CHARS.sub("", str(value))
    return text[:max_length]


def _route_template(request) -> str:
    """Return the matched route template, never the raw request target."""

    route = request.scope.get("route")
    path = getattr(route, "path", None)

    if path is None:
        path = request.url.path

    return _clean(path, 200)


def _client_host(request) -> str:
    host = request.client.host if request.client else "unknown"
    return _clean(host, 64)


def log_security_event(
    event: str,
    *,
    outcome: str,
    request=None,
    actor: dict | None = None,
    status: int | None = None,
    level: int = logging.INFO,
    **metadata,
) -> dict:
    """Emit one structured audit event through the cards.security logger.

    Actor usernames are intentionally omitted: an authenticated actor is
    identified by ID only. A username belongs in ``metadata`` solely for
    pre-authentication events such as a failed login.
    """

    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": _clean(event, 64),
        "outcome": _clean(outcome, 16),
        "actor_id": actor["id"] if actor else None,
        "method": None,
        "route": None,
        "status": status,
        "client": None,
    }

    if request is not None:
        payload["method"] = _clean(request.method, 16)
        payload["route"] = _route_template(request)
        payload["client"] = _client_host(request)

    for key, value in list(metadata.items())[:MAX_METADATA_FIELDS]:
        if value is None:
            continue

        if isinstance(value, (bool, int)):
            payload[_clean(key, 32)] = value
        else:
            payload[_clean(key, 32)] = _clean(value)

    logger.log(
        level,
        "security_event %s",
        json.dumps(payload, sort_keys=True, ensure_ascii=False),
        extra={"security": payload},
    )

    return payload
