"""CLI management commands for Dashboard — ETL admin accounts and SQLite setup.

Usage:
    python -m backend.cli init-db
    python -m backend.cli create-admin
    python -m backend.cli list-admins
    python -m backend.cli reset-password
    python -m backend.cli db-status
    python -m backend.cli prune-sessions
"""
from __future__ import annotations

import argparse
import getpass
import sys

from . import admin_db, auth, config


def _prompt_password_with_confirm(prompt: str = "Password: ") -> tuple[str, str]:
    password = getpass.getpass(prompt)
    confirm = getpass.getpass("Confirm password: ")
    return password, confirm


def cmd_init_db(_args: argparse.Namespace) -> int:
    path = admin_db.init_db()
    print(f"Admin SQLite database initialized: {path}")
    return 0


def cmd_create_admin(_args: argparse.Namespace) -> int:
    path = admin_db.init_db()
    with admin_db.get_connection(path) as conn:
        if admin_db.count_admins(conn) > 0:
            print(
                "Error: An initial admin account already exists. "
                "Duplicate first-admin creation is blocked.",
                file=sys.stderr,
            )
            print(
                "Use the Admin Settings interface to add additional admins, or "
                "`python -m backend.cli reset-password` to recover access.",
                file=sys.stderr,
            )
            return 1

    print("Create the initial administrator account.")
    print(
        f"Password rules: at least {auth.MIN_PASSWORD_LENGTH} characters with "
        "uppercase, lowercase, number, and special character."
    )
    try:
        username = input("Admin username: ").strip()
        auth.validate_username(username)
        display_name = input("Display name (optional): ").strip()
        password, confirm = _prompt_password_with_confirm("Admin password: ")
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        with admin_db.get_connection(path) as conn:
            with admin_db.write_transaction(conn):
                admin = auth.create_admin_user(
                    conn,
                    username=username,
                    password=password,
                    password_confirm=confirm,
                    display_name=display_name or None,
                    is_initial=True,
                )
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Success: Initial admin account '{admin['username']}' created.")
    print(f"Database: {path}")
    print("Login URL: /admin/login")
    return 0


def cmd_list_admins(_args: argparse.Namespace) -> int:
    path = admin_db.init_db()
    with admin_db.get_connection(path) as conn:
        admins = admin_db.list_admins(conn)
    if not admins:
        print("No admin accounts exist yet. Run: python -m backend.cli create-admin")
        return 0
    print(f"{'ID':<4} {'USERNAME':<24} {'ACTIVE':<8} {'INITIAL':<8} {'LAST LOGIN'}")
    for admin in admins:
        print(
            f"{admin['id']:<4} {admin['username']:<24} "
            f"{'yes' if admin['is_active'] else 'no':<8} "
            f"{'yes' if admin['is_initial_admin'] else 'no':<8} "
            f"{admin['last_login_at'] or 'never'}"
        )
    return 0


def cmd_reset_password(_args: argparse.Namespace) -> int:
    path = admin_db.init_db()
    try:
        username = input("Admin username to reset: ").strip()
        if not username:
            print("Error: Username is required.", file=sys.stderr)
            return 1
        with admin_db.get_connection(path) as conn:
            row = admin_db.get_admin_by_username(conn, username)
        if not row:
            print(f"Error: Admin user '{username}' not found.", file=sys.stderr)
            return 1
        password, confirm = _prompt_password_with_confirm("New password: ")
        if password != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            return 1
        auth.validate_password_policy(password, str(row["username"]))
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    now_iso = admin_db.utc_now_iso()
    pw_hash = auth.hash_password(password)
    with admin_db.get_connection(path) as conn:
        with admin_db.write_transaction(conn):
            conn.execute(
                """
                UPDATE admin_users
                SET password_hash = ?, password_changed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (pw_hash, now_iso, now_iso, int(row["id"])),
            )
            revoked = auth.revoke_all_sessions_for_user(conn, int(row["id"]))
            admin_db.log_audit(
                conn,
                "admin.password_reset_cli",
                actor_username="cli",
                target=str(row["username"]),
                details=f"Revoked {revoked} active session(s)",
            )
    print(f"Password updated for '{row['username']}'. Revoked {revoked} active session(s).")
    return 0


def cmd_db_status(_args: argparse.Namespace) -> int:
    path = admin_db.init_db()
    status = admin_db.get_sqlite_status(path)
    print(f"SQLite path: {path}")
    for key, value in status.items():
        print(f"  {key}: {value}")
    return 0 if status.get("status") == "connected" else 1


def cmd_prune_sessions(_args: argparse.Namespace) -> int:
    path = admin_db.init_db()
    with admin_db.get_connection(path) as conn:
        with admin_db.write_transaction(conn):
            sessions_removed, attempts_removed = admin_db.prune_expired(conn)
    print(
        f"Pruned {sessions_removed} expired session(s) and "
        f"{attempts_removed} old login attempt record(s)."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.cli",
        description=f"{config.APP_NAME} admin & database management CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-db", help="Initialize the admin SQLite database and apply migrations.")
    p_init.set_defaults(func=cmd_init_db)

    p_create = sub.add_parser("create-admin", help="Create the initial admin account (one-time bootstrap).")
    p_create.set_defaults(func=cmd_create_admin)

    p_list = sub.add_parser("list-admins", help="List existing administrator accounts.")
    p_list.set_defaults(func=cmd_list_admins)

    p_reset = sub.add_parser("reset-password", help="Reset an admin password and revoke active sessions.")
    p_reset.set_defaults(func=cmd_reset_password)

    p_status = sub.add_parser("db-status", help="Show admin SQLite database status.")
    p_status.set_defaults(func=cmd_db_status)

    p_prune = sub.add_parser("prune-sessions", help="Delete expired sessions and old login attempts.")
    p_prune.set_defaults(func=cmd_prune_sessions)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
