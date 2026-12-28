"""Admin authentication, Argon2id password hashing, sessions, CSRF, and rate limiting."""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import secrets
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import HTTPException, Request, Response

from . import admin_db, config

logger = logging.getLogger(__name__)

# Argon2id with strong balanced defaults suitable for multi-worker VPS deployments.
_password_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=65536,  # 64 MiB
    parallelism=2,
    hash_len=32,
    salt_len=16,
)

# Pre-computed dummy hash to mitigate username enumeration via timing side-channel.
_DUMMY_HASH = _password_hasher.hash(secrets.token_urlsafe(32))

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 256


@dataclass(frozen=True)
class SessionContext:
    session_id: str
    user_id: int
    username: str
    display_name: str
    role: str
    csrf_token: str
    created_at: str
    expires_at: str
    ip_address: str | None


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _password_hasher.check_needs_rehash(password_hash)
    except Exception:
        return False


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def normalize_username(username: str) -> str:
    return (username or "").strip()


def validate_username(username: str) -> str:
    clean = normalize_username(username)
    if not USERNAME_RE.match(clean):
        raise ValueError(
            "Username must be 3–64 characters and start with a letter or digit "
            "(allowed: letters, digits, '.', '_', '-')."
        )
    return clean


def validate_password_policy(password: str, username: str | None = None) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters long.")
    if not any(ch.isupper() for ch in password):
        raise ValueError("Password must include at least one uppercase letter.")
    if not any(ch.islower() for ch in password):
        raise ValueError("Password must include at least one lowercase letter.")
    if not any(ch.isdigit() for ch in password):
        raise ValueError("Password must include at least one number.")
    if not any(not ch.isalnum() and not ch.isspace() for ch in password):
        raise ValueError("Password must include at least one special character (e.g. !@#$%^&*).")
    if password.strip() != password:
        raise ValueError("Password must not start or end with spaces.")
    if username and username.lower() in password.lower():
        raise ValueError("Password must not contain the username.")


def get_client_ip(request: Request) -> str:
    if config.trust_proxy_headers():
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            first_ip = forwarded.split(",", 1)[0].strip()
            if first_ip:
                return first_ip[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def is_https_request(request: Request) -> bool:
    mode = config.get_cookie_secure_mode()
    if mode == "false":
        return False
    if config.trust_proxy_headers():
        proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        if proto == "https":
            return True
    is_https = request.url.scheme == "https"
    if mode == "true" and not is_https:
        # Browsers silently discard Secure cookies on HTTP origins, including
        # the documented http://host:1415 deployment. Proxies should provide
        # X-Forwarded-Proto: https when TLS terminates upstream.
        logger.warning("COOKIE_SECURE=true but request is not HTTPS; issuing a non-Secure cookie for this HTTP origin")
    return is_https


def set_session_cookie(
    response: Response,
    request: Request,
    raw_token: str,
    csrf_token: str,
) -> None:
    secure = is_https_request(request)
    max_age = config.get_session_ttl_hours() * 3600
    response.set_cookie(
        key=config.SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        key=config.CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    secure = is_https_request(request)
    response.delete_cookie(
        key=config.SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    response.delete_cookie(
        key=config.CSRF_COOKIE_NAME,
        path="/",
        httponly=False,
        secure=secure,
        samesite="lax",
    )


# ---------------------------------------------------------------------------
# Rate limiting (SQLite-backed so all Uvicorn workers share limits)
# ---------------------------------------------------------------------------

def check_rate_limit(conn: sqlite3.Connection, username: str, ip_address: str) -> tuple[bool, int]:
    """Return (is_blocked, retry_after_seconds)."""
    window_seconds, max_per_user, max_per_ip = config.get_rate_limit_config()
    now_ts = int(time.time())
    since_ts = now_ts - window_seconds
    clean_user = username.strip().lower()

    user_row = conn.execute(
        """
        SELECT COUNT(*) AS cnt, MIN(attempted_at) AS oldest
        FROM login_attempts
        WHERE ip_address = ? AND username = ? AND attempted_at >= ? AND succeeded = 0
        """,
        (ip_address, clean_user, since_ts),
    ).fetchone()
    if user_row and int(user_row["cnt"]) >= max_per_user:
        oldest = int(user_row["oldest"] or now_ts)
        return True, max(1, (oldest + window_seconds) - now_ts)

    ip_row = conn.execute(
        """
        SELECT COUNT(*) AS cnt, MIN(attempted_at) AS oldest
        FROM login_attempts
        WHERE ip_address = ? AND attempted_at >= ? AND succeeded = 0
        """,
        (ip_address, since_ts),
    ).fetchone()
    if ip_row and int(ip_row["cnt"]) >= max_per_ip:
        oldest = int(ip_row["oldest"] or now_ts)
        return True, max(1, (oldest + window_seconds) - now_ts)

    return False, 0


def record_login_attempt(
    conn: sqlite3.Connection,
    username: str,
    ip_address: str,
    succeeded: bool,
) -> None:
    now_ts = int(time.time())
    clean_user = username.strip().lower()[:64]
    conn.execute(
        """
        INSERT INTO login_attempts (username, ip_address, attempted_at, succeeded)
        VALUES (?, ?, ?, ?)
        """,
        (clean_user, ip_address, now_ts, 1 if succeeded else 0),
    )
    if succeeded:
        conn.execute(
            """
            DELETE FROM login_attempts
            WHERE ip_address = ? AND username = ? AND succeeded = 0
            """,
            (ip_address, clean_user),
        )


# ---------------------------------------------------------------------------
# User & Session lifecycle
# ---------------------------------------------------------------------------

def create_admin_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    password_confirm: str,
    display_name: str | None = None,
    is_initial: bool = False,
    actor_user_id: int | None = None,
    actor_username: str | None = None,
    ip_address: str | None = None,
) -> dict[str, Any]:
    clean_username = validate_username(username)
    if password != password_confirm:
        raise ValueError("Passwords do not match.")
    validate_password_policy(password, clean_username)

    if is_initial and admin_db.count_admins(conn) > 0:
        raise RuntimeError(
            "An initial admin account already exists. Duplicate first-admin creation is blocked."
        )

    if admin_db.get_admin_by_username(conn, clean_username):
        raise ValueError("An admin account with this username already exists.")

    now = admin_db.utc_now_iso()
    clean_display = (display_name or "").strip()[:100] or clean_username
    pw_hash = hash_password(password)

    cursor = conn.execute(
        """
        INSERT INTO admin_users (
            username, display_name, password_hash, role, is_active,
            is_initial_admin, created_at, updated_at, password_changed_at
        ) VALUES (?, ?, ?, 'admin', 1, ?, ?, ?, ?)
        """,
        (
            clean_username,
            clean_display,
            pw_hash,
            1 if is_initial else 0,
            now,
            now,
            now,
        ),
    )
    user_id = int(cursor.lastrowid)
    admin_db.log_audit(
        conn,
        "admin.initial_created" if is_initial else "admin.created",
        actor_user_id=actor_user_id,
        actor_username=actor_username or ("cli" if is_initial else None),
        target=clean_username,
        details="Initial bootstrap admin account created" if is_initial else "Additional admin created",
        ip_address=ip_address,
    )
    row = admin_db.get_admin_by_id(conn, user_id)
    assert row is not None
    return admin_db.serialize_admin(row)


def create_session(
    conn: sqlite3.Connection,
    user_id: int,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[str, str, str, str]:
    """Create a persistent session and return (session_id, raw_token, csrf_token, expires_at)."""
    now = admin_db.utc_now()
    expires = now + dt.timedelta(hours=config.get_session_ttl_hours())
    session_id = uuid.uuid4().hex
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    now_iso = now.isoformat()
    expires_iso = expires.isoformat()
    conn.execute(
        """
        INSERT INTO admin_sessions (
            id, user_id, token_hash, csrf_token, created_at, expires_at, last_seen_at,
            ip_address, user_agent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session_id,
            user_id,
            hash_token(raw_token),
            csrf_token,
            now_iso,
            expires_iso,
            now_iso,
            ip_address,
            (user_agent or "")[:240] or None,
        ),
    )
    return session_id, raw_token, csrf_token, expires_iso


def authenticate_admin(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    ip_address: str,
    user_agent: str | None = None,
) -> tuple[dict[str, Any], str, str, str]:
    """Validate credentials, enforce rate limits, and create a new session."""
    blocked, retry_after = check_rate_limit(conn, username, ip_address)
    if blocked:
        admin_db.log_audit(
            conn,
            "auth.rate_limited",
            actor_username=normalize_username(username)[:64],
            details=f"Retry after {retry_after}s",
            ip_address=ip_address,
        )
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed login attempts. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    clean_user = normalize_username(username)
    row = admin_db.get_admin_by_username(conn, clean_user) if clean_user else None

    if not row or not bool(row["is_active"]):
        verify_password(_DUMMY_HASH, password or "")
        record_login_attempt(conn, clean_user, ip_address, succeeded=False)
        admin_db.log_audit(
            conn,
            "auth.login_failed",
            actor_username=clean_user[:64] or "(empty)",
            details="Invalid credentials or inactive account",
            ip_address=ip_address,
        )
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    if not verify_password(str(row["password_hash"]), password or ""):
        record_login_attempt(conn, clean_user, ip_address, succeeded=False)
        admin_db.log_audit(
            conn,
            "auth.login_failed",
            actor_user_id=int(row["id"]),
            actor_username=str(row["username"]),
            details="Incorrect password",
            ip_address=ip_address,
        )
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    now_iso = admin_db.utc_now_iso()
    if needs_rehash(str(row["password_hash"])):
        new_hash = hash_password(password)
        conn.execute(
            "UPDATE admin_users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (new_hash, now_iso, int(row["id"])),
        )

    conn.execute(
        "UPDATE admin_users SET last_login_at = ?, updated_at = ? WHERE id = ?",
        (now_iso, now_iso, int(row["id"])),
    )
    record_login_attempt(conn, clean_user, ip_address, succeeded=True)
    admin_db.prune_expired(conn)

    _, raw_token, csrf_token, expires_at = create_session(
        conn,
        int(row["id"]),
        ip_address=ip_address,
        user_agent=user_agent,
    )
    admin_db.log_audit(
        conn,
        "auth.login_success",
        actor_user_id=int(row["id"]),
        actor_username=str(row["username"]),
        ip_address=ip_address,
    )
    updated_row = admin_db.get_admin_by_id(conn, int(row["id"]))
    assert updated_row is not None
    return admin_db.serialize_admin(updated_row), raw_token, csrf_token, expires_at


def lookup_session(conn: sqlite3.Connection, raw_token: str | None) -> SessionContext | None:
    if not raw_token:
        return None
    token_hash = hash_token(raw_token)
    now_iso = admin_db.utc_now_iso()
    row = conn.execute(
        """
        SELECT s.id AS session_id, s.csrf_token, s.created_at, s.expires_at, s.ip_address,
               u.id AS user_id, u.username, u.display_name, u.role, u.is_active
        FROM admin_sessions s
        JOIN admin_users u ON u.id = s.user_id
        WHERE s.token_hash = ?
        """,
        (token_hash,),
    ).fetchone()
    if not row:
        return None
    if row["expires_at"] <= now_iso or not bool(row["is_active"]):
        conn.execute("DELETE FROM admin_sessions WHERE id = ?", (row["session_id"],))
        return None
    conn.execute(
        "UPDATE admin_sessions SET last_seen_at = ? WHERE id = ?",
        (now_iso, row["session_id"]),
    )
    return SessionContext(
        session_id=str(row["session_id"]),
        user_id=int(row["user_id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"] or row["username"]),
        role=str(row["role"]),
        csrf_token=str(row["csrf_token"]),
        created_at=str(row["created_at"]),
        expires_at=str(row["expires_at"]),
        ip_address=row["ip_address"],
    )


def revoke_session_by_token(conn: sqlite3.Connection, raw_token: str | None) -> None:
    if not raw_token:
        return
    conn.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (hash_token(raw_token),))


def revoke_other_sessions(conn: sqlite3.Connection, user_id: int, keep_session_id: str) -> int:
    cur = conn.execute(
        "DELETE FROM admin_sessions WHERE user_id = ? AND id != ?",
        (user_id, keep_session_id),
    )
    return cur.rowcount


def revoke_all_sessions_for_user(conn: sqlite3.Connection, user_id: int) -> int:
    cur = conn.execute("DELETE FROM admin_sessions WHERE user_id = ?", (user_id,))
    return cur.rowcount


def list_user_sessions(
    conn: sqlite3.Connection,
    user_id: int,
    current_session_id: str,
) -> list[dict[str, Any]]:
    now_iso = admin_db.utc_now_iso()
    rows = conn.execute(
        """
        SELECT id, created_at, expires_at, last_seen_at, ip_address, user_agent
        FROM admin_sessions
        WHERE user_id = ? AND expires_at > ?
        ORDER BY last_seen_at DESC
        """,
        (user_id, now_iso),
    ).fetchall()
    return [
        {
            "id": str(row["id"]),
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "last_seen_at": row["last_seen_at"],
            "ip_address": row["ip_address"] or "unknown",
            "user_agent": row["user_agent"] or "unknown",
            "is_current": str(row["id"]) == current_session_id,
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------

def get_optional_session(request: Request) -> SessionContext | None:
    raw_token = request.cookies.get(config.SESSION_COOKIE_NAME)
    if not raw_token:
        return None
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            return lookup_session(conn, raw_token)


def require_admin(request: Request) -> SessionContext:
    session = get_optional_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return session


def require_csrf(request: Request, session: SessionContext) -> None:
    header_token = request.headers.get(config.CSRF_HEADER_NAME, "").strip()
    if not header_token or not secrets.compare_digest(header_token, session.csrf_token):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
    origin = request.headers.get("origin")
    if origin:
        expected_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        allowed_origins = set(config.get_cors_origins())
        origin_clean = origin.rstrip("/")
        if expected_host and origin_clean not in allowed_origins:
            from urllib.parse import urlparse
            parsed_origin = urlparse(origin_clean)
            origin_netloc = parsed_origin.netloc.lower()
            expected_lower = expected_host.split(",", 1)[0].strip().lower()
            same_netloc = origin_netloc == expected_lower
            # Reverse proxies sometimes pass Host without the external port (e.g. $host instead of $http_host).
            proxy_same_hostname = (
                config.trust_proxy_headers()
                and ":" not in expected_lower
                and (parsed_origin.hostname or "").lower() == expected_lower
            )
            if not same_netloc and not proxy_same_hostname:
                raise HTTPException(status_code=403, detail="Cross-origin request denied.")


def require_admin_csrf(request: Request) -> SessionContext:
    session = require_admin(request)
    require_csrf(request, session)
    return session
