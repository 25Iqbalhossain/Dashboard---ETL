"""Persistent SQLite storage for admin authentication, sessions, audit logs, and app settings.

The primary business database (PostgreSQL) is never replaced or modified by this module.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import config

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

MIGRATIONS: dict[int, list[str]] = {
    1: [
        """
        CREATE TABLE IF NOT EXISTS admin_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            display_name TEXT,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'admin',
            is_active INTEGER NOT NULL DEFAULT 1,
            is_initial_admin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_login_at TEXT,
            password_changed_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS admin_sessions (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            csrf_token TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            ip_address TEXT,
            user_agent TEXT,
            FOREIGN KEY (user_id) REFERENCES admin_users(id) ON DELETE CASCADE
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_admin_sessions_user_id
        ON admin_sessions(user_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_admin_sessions_expires_at
        ON admin_sessions(expires_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            ip_address TEXT NOT NULL,
            attempted_at INTEGER NOT NULL,
            succeeded INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_login_attempts_lookup
        ON login_attempts(ip_address, username, attempted_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            updated_by INTEGER,
            FOREIGN KEY (updated_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_user_id INTEGER,
            actor_username TEXT,
            action TEXT NOT NULL,
            target TEXT,
            details TEXT,
            ip_address TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (actor_user_id) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at
        ON audit_logs(created_at DESC)
        """,
    ]
}


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def ensure_db_directory(db_path: Path) -> None:
    parent = db_path.parent
    if not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(parent, 0o750)
            except OSError:
                pass


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a configured SQLite connection safe for multi-worker Uvicorn access."""
    target = (db_path or config.get_admin_db_path()).resolve()
    ensure_db_directory(target)
    timeout_ms = config.get_sqlite_busy_timeout_ms()
    conn = sqlite3.connect(
        str(target),
        timeout=timeout_ms / 1000.0,
        isolation_level=None,  # explicit transaction control
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(f"PRAGMA busy_timeout = {timeout_ms};")
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
    except sqlite3.OperationalError:
        # Another worker may be briefly initializing WAL mode; busy_timeout retries most cases.
        logger.debug("SQLite journal_mode=WAL temporarily unavailable; continuing.")
    conn.execute("PRAGMA temp_store = MEMORY;")
    return conn


@contextmanager
def get_connection(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_transaction(conn: sqlite3.Connection, retries: int = 5) -> Iterator[sqlite3.Connection]:
    """Run an immediate write transaction with brief retry for multi-worker contention."""
    for attempt in range(retries):
        try:
            conn.execute("BEGIN IMMEDIATE;")
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == retries - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
    try:
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def init_db(db_path: Path | None = None) -> Path:
    """Initialize SQLite schema and apply pending migrations idempotently."""
    target = (db_path or config.get_admin_db_path()).resolve()
    with get_connection(target) as conn:
        with write_transaction(conn):
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            for version in sorted(MIGRATIONS):
                if version in applied:
                    continue
                for statement in MIGRATIONS[version]:
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, utc_now_iso()),
                )

            # Seed default theme preference only if not yet present
            conn.execute(
                """
                INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)
                VALUES ('theme', ?, ?, NULL)
                """,
                (config.DEFAULT_THEME, utc_now_iso()),
            )
    if os.name == "posix" and target.exists():
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return target


def get_schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
    return int(row["v"]) if row and row["v"] is not None else 0


def get_sqlite_status(db_path: Path | None = None) -> dict[str, Any]:
    """Return safe, credential-free SQLite health and metadata."""
    target = (db_path or config.get_admin_db_path()).resolve()
    try:
        with get_connection(target) as conn:
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            foreign_keys = bool(conn.execute("PRAGMA foreign_keys;").fetchone()[0])
            busy_timeout = int(conn.execute("PRAGMA busy_timeout;").fetchone()[0])
            schema_version = get_schema_version(conn)
            admin_count = int(conn.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0])
            active_admins = int(
                conn.execute("SELECT COUNT(*) FROM admin_users WHERE is_active = 1").fetchone()[0]
            )
            active_sessions = int(
                conn.execute(
                    "SELECT COUNT(*) FROM admin_sessions WHERE expires_at > ?",
                    (utc_now_iso(),),
                ).fetchone()[0]
            )
        size_bytes = target.stat().st_size if target.exists() else 0
        return {
            "status": "connected",
            "filename": target.name,
            "directory_configured": True,
            "journal_mode": str(journal_mode).upper(),
            "foreign_keys": foreign_keys,
            "busy_timeout_ms": busy_timeout,
            "schema_version": schema_version,
            "size_bytes": size_bytes,
            "admin_count": admin_count,
            "active_admin_count": active_admins,
            "active_session_count": active_sessions,
        }
    except Exception:
        logger.exception("SQLite status check failed")
        return {
            "status": "error",
            "filename": target.name,
            "directory_configured": target.parent.exists(),
        }


# ---------------------------------------------------------------------------
# Audit logs & Settings helpers
# ---------------------------------------------------------------------------

def log_audit(
    conn: sqlite3.Connection,
    action: str,
    *,
    actor_user_id: int | None = None,
    actor_username: str | None = None,
    target: str | None = None,
    details: str | None = None,
    ip_address: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs (
            actor_user_id, actor_username, action, target, details, ip_address, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            actor_user_id,
            actor_username,
            action,
            target,
            details,
            ip_address,
            utc_now_iso(),
        ),
    )


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def get_all_settings(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM app_settings ORDER BY key").fetchall()
    return {str(row["key"]): str(row["value"]) for row in rows}


def set_setting(
    conn: sqlite3.Connection,
    key: str,
    value: str,
    updated_by: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO app_settings (key, value, updated_at, updated_by)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at,
            updated_by = excluded.updated_by
        """,
        (key, value, utc_now_iso(), updated_by),
    )


# ---------------------------------------------------------------------------
# Admin users
# ---------------------------------------------------------------------------

def serialize_admin(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "display_name": row["display_name"] or row["username"],
        "role": str(row["role"]),
        "is_active": bool(row["is_active"]),
        "is_initial_admin": bool(row["is_initial_admin"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "last_login_at": row["last_login_at"],
        "password_changed_at": row["password_changed_at"],
    }


def count_admins(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0])


def count_active_admins(conn: sqlite3.Connection) -> int:
    return int(
        conn.execute("SELECT COUNT(*) FROM admin_users WHERE is_active = 1").fetchone()[0]
    )


def get_admin_by_username(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM admin_users WHERE username = ? COLLATE NOCASE",
        (username.strip(),),
    ).fetchone()


def get_admin_by_id(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM admin_users WHERE id = ?", (user_id,)).fetchone()


def list_admins(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM admin_users ORDER BY id ASC").fetchall()
    return [serialize_admin(row) for row in rows]


# ---------------------------------------------------------------------------
# Sessions & pruning
# ---------------------------------------------------------------------------

def prune_expired(conn: sqlite3.Connection) -> tuple[int, int]:
    """Delete expired sessions and login attempt records older than 24 hours."""
    now_iso = utc_now_iso()
    cutoff_ts = int(time.time()) - 86400
    s_cur = conn.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (now_iso,))
    a_cur = conn.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (cutoff_ts,))
    return s_cur.rowcount, a_cur.rowcount


def list_audit_logs(
    conn: sqlite3.Connection,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    safe_limit = max(1, min(limit, 200))
    safe_offset = max(0, offset)
    total = int(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])
    rows = conn.execute(
        """
        SELECT id, actor_user_id, actor_username, action, target, details, ip_address, created_at
        FROM audit_logs
        ORDER BY id DESC
        LIMIT ? OFFSET ?
        """,
        (safe_limit, safe_offset),
    ).fetchall()
    return total, [dict(row) for row in rows]
