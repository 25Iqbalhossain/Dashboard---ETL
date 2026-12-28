"""Centralized runtime configuration loaded from environment variables.

Never exposes or logs secrets such as DATABASE_URL.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")

APP_NAME = "Dashboard — ETL"
APP_VERSION = "2.0.0"

DEFAULT_LINUX_ADMIN_DB_PATH = Path("/var/lib/dashboard-etl/admin.sqlite3")
DEFAULT_LOCAL_ADMIN_DB_PATH = ROOT_DIR / "data" / "admin.sqlite3"

SESSION_COOKIE_NAME = "dashboard_session"
CSRF_COOKIE_NAME = "dashboard_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"

VALID_THEMES = ("system", "light", "dark")
DEFAULT_THEME = "system"


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, value)


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def get_admin_db_path() -> Path:
    """Return the absolute path to the persistent admin SQLite database."""
    configured = os.getenv("ADMIN_DB_PATH", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if os.name == "posix":
        return DEFAULT_LINUX_ADMIN_DB_PATH
    return DEFAULT_LOCAL_ADMIN_DB_PATH.resolve()


def get_sqlite_busy_timeout_ms() -> int:
    return _int_env("SQLITE_BUSY_TIMEOUT_MS", 5000, minimum=1000)


def get_session_ttl_hours() -> int:
    return _int_env("SESSION_TTL_HOURS", 12, minimum=1)


def get_cookie_secure_mode() -> str:
    """Return 'true', 'false', or 'auto'."""
    raw = os.getenv("COOKIE_SECURE", "auto").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return "true"
    if raw in ("0", "false", "no", "off"):
        return "false"
    return "auto"


def get_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "").strip()
    if not raw:
        return []
    return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]


def trust_proxy_headers() -> bool:
    return _bool_env("TRUST_PROXY_HEADERS", True)


def get_rate_limit_config() -> tuple[int, int, int]:
    """Return (window_seconds, max_per_user_ip, max_per_ip)."""
    window_seconds = _int_env("LOGIN_RATE_LIMIT_WINDOW_SECONDS", 900, minimum=60)
    max_per_user = _int_env("LOGIN_RATE_LIMIT_MAX_PER_USER", 5, minimum=3)
    max_per_ip = _int_env("LOGIN_RATE_LIMIT_MAX_PER_IP", 15, minimum=5)
    return window_seconds, max_per_user, max_per_ip
