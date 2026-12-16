import base64
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import database
from app.models import LoginRequest, MeResponse, TokenResponse
from app.security_logging import log_security_event


router = APIRouter()

# Password hashing parameters (stdlib scrypt).
# Memory required is roughly 128 * N * r bytes (128 MiB at the defaults below).
SCRYPT_N = 2 ** 17
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16
# hashlib.scrypt defaults to a 32 MiB maxmem (OpenSSL), which is too small for
# N=2**17. Raise it explicitly so hashing and verification can succeed.
SCRYPT_MAXMEM = 256 * 1024 * 1024

# Opaque bearer tokens.
TOKEN_BYTES = 32
TOKEN_TTL_SECONDS = 8 * 60 * 60

# Login rate limiting, scoped to both client address and username so one
# account cannot be locked out from everywhere by an attacker.
MAX_FAILED_LOGINS = 5
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_LOCKOUT_SECONDS = 15 * 60

# Finding N-3: a second, aggregate limit per client address across every
# username, so rotating usernames cannot keep a password spray running forever.
# It is deliberately higher than MAX_FAILED_LOGINS so a legitimate user who
# mistypes a password repeatedly never reaches it.
MAX_FAILED_LOGINS_PER_IP = 20

# Finding N-3: minimum length accepted for the bootstrap admin password.
MIN_BOOTSTRAP_ADMIN_PASSWORD_LENGTH = 15

bearer_scheme = HTTPBearer(auto_error=False)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value.encode("ascii"))


def hash_password(password: str) -> str:
    """Return a salted scrypt hash in a self-describing string format."""

    salt = secrets.token_bytes(SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
        maxmem=SCRYPT_MAXMEM,
    )

    return "$".join(
        (
            "scrypt",
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            _encode(salt),
            _encode(derived),
        )
    )


def _parse_stored_hash(stored_hash: str):
    """Return (n, r, p, salt, expected) for a valid scrypt hash, else None."""

    try:
        algorithm, n_text, r_text, p_text, salt_text, hash_text = (
            stored_hash.split("$")
        )
    except (AttributeError, ValueError):
        return None

    if algorithm != "scrypt":
        return None

    try:
        n = int(n_text)
        r = int(r_text)
        p = int(p_text)
        salt = _decode(salt_text)
        expected = _decode(hash_text)
    except (ValueError, TypeError):
        return None

    # Reject malformed or excessive parameters from a corrupted row.
    if n < 2 or n > 2 ** 20 or n & (n - 1) or r < 1 or p < 1:
        return None

    return n, r, p, salt, expected


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash.

    The parameters stored alongside the hash are used, so hashes created with
    older (weaker) settings remain verifiable.
    """

    parsed = _parse_stored_hash(stored_hash)

    if parsed is None:
        return False

    n, r, p, salt, expected = parsed

    # Do not attempt derivations that exceed the explicit memory limit.
    if 128 * n * r > SCRYPT_MAXMEM:
        return False

    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=SCRYPT_MAXMEM,
        )
    except (ValueError, MemoryError):
        return False

    return hmac.compare_digest(derived, expected)


def _password_hash_needs_rehash(stored_hash: str) -> bool:
    """Return True when a verified hash is weaker than the current settings."""

    parsed = _parse_stored_hash(stored_hash)

    if parsed is None:
        return False

    n, r, p, _, expected = parsed

    if len(expected) < SCRYPT_DKLEN:
        return True

    if p < SCRYPT_P:
        return True

    # Compare memory cost so a stronger stored hash is never downgraded.
    return n * r < SCRYPT_N * SCRYPT_R


# Used for unknown usernames so they cost the same as a real verification.
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest stored for a bearer token."""

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_token(user_id: int, ttl_seconds: int | None = None) -> str:
    """Create an opaque token and persist only its hash."""

    lifetime = TOKEN_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    token = secrets.token_urlsafe(TOKEN_BYTES)
    expires_at = (_utcnow() + timedelta(seconds=lifetime)).isoformat()

    database.create_session(hash_token(token), user_id, expires_at)

    return token


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _rate_limited(locked_until: datetime) -> HTTPException:
    retry_after = max(
        1,
        int((locked_until - _utcnow()).total_seconds()) + 1,
    )
    return HTTPException(
        status_code=429,
        detail="Too many failed login attempts. Try again later.",
        headers={"Retry-After": str(retry_after)},
    )


def _client_ip(request: Request) -> str:
    """Return the peer address of the connection.

    Forwarded headers such as X-Forwarded-For and X-Real-IP are deliberately
    ignored because they are client-controlled unless a trusted proxy has been
    configured; honouring them would let an attacker choose their own bucket.
    """

    return request.client.host if request.client else "unknown"


def _attempt_key(scope: str, *parts: str) -> str:
    """Hash one rate-limit key with its scope as the leading field.

    Keeping the scope first means an all-whitespace username, which normalizes
    to an empty string, can never collide with the aggregate per-IP key.
    """

    material = "\0".join((scope, *parts)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _login_attempt_key(request: Request, username: str) -> str:
    """Key failures by client address and normalized username."""

    normalized = " ".join(username.split()).casefold()
    return _attempt_key("account", _client_ip(request), normalized)


def _ip_attempt_key(request: Request) -> str:
    """Key failures by client address alone, across all usernames."""

    return _attempt_key("ip", _client_ip(request))


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(
        bearer_scheme
    ),
) -> dict:
    """Resolve the authenticated user from a bearer token."""

    if credentials is None or credentials.scheme.lower() != "bearer":
        log_security_event(
            "auth.token.rejected",
            outcome="failure",
            request=request,
            status=401,
            level=logging.WARNING,
            reason="missing_credentials",
        )
        raise _unauthorized("Not authenticated")

    session = database.get_session(hash_token(credentials.credentials))

    if session is None:
        log_security_event(
            "auth.token.rejected",
            outcome="failure",
            request=request,
            status=401,
            level=logging.WARNING,
            reason="invalid_token",
        )
        raise _unauthorized("Invalid or expired token")

    try:
        expires_at = datetime.fromisoformat(session["expires_at"])
    except (TypeError, ValueError):
        database.delete_session(session["token_hash"])
        log_security_event(
            "auth.token.rejected",
            outcome="failure",
            request=request,
            status=401,
            level=logging.WARNING,
            reason="malformed_session",
        )
        raise _unauthorized("Invalid or expired token")

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if expires_at <= _utcnow():
        database.delete_session(session["token_hash"])
        log_security_event(
            "auth.token.rejected",
            outcome="failure",
            request=request,
            status=401,
            level=logging.WARNING,
            reason="expired_token",
        )
        raise _unauthorized("Invalid or expired token")

    return {
        "id": session["user_id"],
        "username": session["username"],
        "role": session["role"],
    }


def require_admin(
    request: Request,
    user: dict = Depends(get_current_user),
) -> dict:
    """Allow only users with the admin role."""

    if user["role"] != "admin":
        log_security_event(
            "authz.denied",
            outcome="failure",
            request=request,
            actor=user,
            status=403,
            level=logging.WARNING,
            reason="insufficient_role",
            required_role="admin",
        )
        raise HTTPException(
            status_code=403,
            detail="Admin privileges required",
        )

    return user


def ensure_bootstrap_admin():
    """Create the first admin from environment variables when needed.

    Startup must fail rather than fall back to default credentials, and rather
    than accept a bootstrap password that is too short to resist an offline
    crack of the stored hash.
    """

    if database.count_users() > 0:
        return

    username = os.environ.get("BOOTSTRAP_ADMIN_USERNAME", "").strip()
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")

    if not username or not password:
        raise RuntimeError(
            "No users exist and bootstrap credentials are missing. "
            "Set BOOTSTRAP_ADMIN_USERNAME and BOOTSTRAP_ADMIN_PASSWORD "
            "before starting the API."
        )

    # The length is measured on the raw value, because surrounding whitespace
    # belongs to the secret. The password itself is never disclosed.
    if len(password) < MIN_BOOTSTRAP_ADMIN_PASSWORD_LENGTH:
        raise RuntimeError(
            "BOOTSTRAP_ADMIN_PASSWORD is too short to bootstrap an admin. "
            f"Set BOOTSTRAP_ADMIN_PASSWORD to at least "
            f"{MIN_BOOTSTRAP_ADMIN_PASSWORD_LENGTH} characters before "
            "starting the API."
        )

    try:
        database.create_user(
            username,
            hash_password(password),
            "admin",
            _utcnow().isoformat(),
        )
    except database.UserAlreadyExistsError:
        # Another process may have won the startup race between count_users()
        # and the INSERT. Treat an existing admin with the same configured
        # username as success; anything else is still a real configuration
        # error and must fail startup.
        existing = database.get_user_by_username(username)

        if existing is not None and existing["role"] == "admin":
            return

        raise


@router.post("/auth/login", response_model=TokenResponse)
def login(credentials: LoginRequest, request: Request):
    """Exchange a username and password for a bearer token."""

    now = _utcnow()
    attempt_key = _login_attempt_key(request, credentials.username)
    ip_attempt_key = _ip_attempt_key(request)

    # Both scopes share the stored counter/window mechanism. Each entry is
    # (key, failure limit, audit reason) and both are enforced before any
    # password is verified.
    limits = (
        (attempt_key, MAX_FAILED_LOGINS, "account_locked"),
        (ip_attempt_key, MAX_FAILED_LOGINS_PER_IP, "ip_rate_limited"),
    )

    locked = []

    for scoped_key, _limit, reason in limits:
        attempt = database.get_login_attempt(scoped_key)
        locked_until = _parse_timestamp(
            attempt["locked_until"] if attempt is not None else None
        )

        if locked_until is not None and locked_until > now:
            locked.append((locked_until, reason))

    if locked:
        # The latest expiry is the binding constraint, so Retry-After reflects
        # how long the client actually has to wait.
        binding_until, reason = max(locked, key=lambda entry: entry[0])

        log_security_event(
            "auth.login.rate_limited",
            outcome="failure",
            request=request,
            status=429,
            level=logging.WARNING,
            reason=reason,
            username=credentials.username,
        )
        raise _rate_limited(binding_until)

    user = database.get_user_by_username(credentials.username)
    stored_hash = (
        user["password_hash"] if user is not None else DUMMY_PASSWORD_HASH
    )

    # Verification always runs, even for an unknown username.
    password_ok = verify_password(credentials.password, stored_hash)

    if user is None or not password_ok:
        window_start_iso = (
            now - timedelta(seconds=LOGIN_WINDOW_SECONDS)
        ).isoformat()
        locked_until_iso = (
            now + timedelta(seconds=LOGIN_LOCKOUT_SECONDS)
        ).isoformat()

        # One failure is counted in both scopes, so rotating usernames still
        # advances the aggregate per-IP limit.
        for scoped_key, limit, _reason in limits:
            database.record_login_failure(
                scoped_key,
                now.isoformat(),
                window_start_iso,
                limit,
                locked_until_iso,
            )

        log_security_event(
            "auth.login.failed",
            outcome="failure",
            request=request,
            status=401,
            level=logging.WARNING,
            reason="invalid_credentials",
            username=credentials.username,
        )
        raise _unauthorized("Invalid username or password")

    # Transparently upgrade hashes created with older, weaker parameters.
    # Only reached after a successful verification, so failed logins never
    # rewrite the stored hash.
    if _password_hash_needs_rehash(stored_hash):
        try:
            database.update_user_password_hash(
                user["id"],
                hash_password(credentials.password),
            )
        except Exception:
            # A rehash failure must not block an otherwise valid login.
            pass

    # Only the per-account counter is cleared. A valid login must not launder
    # the aggregate evidence of an ongoing spray from the same address.
    database.clear_login_failures(attempt_key)
    database.delete_expired_sessions(now.isoformat())
    token = issue_token(user["id"])

    log_security_event(
        "auth.login.succeeded",
        outcome="success",
        request=request,
        actor=user,
        status=200,
    )

    return TokenResponse(
        access_token=token,
        username=user["username"],
        role=user["role"],
    )


@router.get("/auth/me", response_model=MeResponse)
def me(user: dict = Depends(get_current_user)):
    """Return the identity bound to the presented bearer token.

    Batch C: the board frontend needs the caller's numeric user id to run
    the "My Cards" filter (GET /cards?assignee=<id>) without inventing a
    user-management endpoint. The payload is derived entirely from the
    server-side session (tokens are opaque and server-stored, so the
    client cannot assert an identity); no user list or profile data is
    exposed, keeping this narrower than the still-unapproved GET /users.
    """

    return user


@router.post("/auth/logout", status_code=204)
def logout(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(
        bearer_scheme
    ),
):
    """Revoke the bearer token used for this request."""

    user = get_current_user(request, credentials)
    database.delete_session(hash_token(credentials.credentials))

    log_security_event(
        "auth.logout",
        outcome="success",
        request=request,
        actor=user,
        status=204,
    )

    return Response(status_code=204)
