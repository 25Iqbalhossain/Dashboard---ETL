"""Automated test suite for SQLite admin auth, security, API routes, and CSV dashboard flow.

Uses only stdlib unittest + FastAPI/Uvicorn/requests (already installed in .venv).
Never modifies PostgreSQL data or uses real production credentials.
"""
from __future__ import annotations

import concurrent.futures
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import requests

# Configure an isolated temporary SQLite database BEFORE importing backend modules.
_TEST_TMPDIR = tempfile.TemporaryDirectory(prefix="dashboard_etl_test_")
_TEST_DB_PATH = Path(_TEST_TMPDIR.name) / "admin_test.sqlite3"
os.environ["ADMIN_DB_PATH"] = str(_TEST_DB_PATH)
os.environ["COOKIE_SECURE"] = "true"  # verify forced-secure setting remains usable on the HTTP test origin
os.environ["LOGIN_RATE_LIMIT_MAX_PER_USER"] = "4"
os.environ["LOGIN_RATE_LIMIT_MAX_PER_IP"] = "12"
os.environ["LOGIN_RATE_LIMIT_WINDOW_SECONDS"] = "300"

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend import admin_db, auth, config, services  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class AdminDbAndAuthUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="dashboard_unit_")
        self.db_path = Path(self.tmp.name) / "unit.sqlite3"
        admin_db.init_db(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_sqlite_pragmas_and_schema(self) -> None:
        status = admin_db.get_sqlite_status(self.db_path)
        self.assertEqual(status["status"], "connected")
        self.assertEqual(status["journal_mode"], "WAL")
        self.assertTrue(status["foreign_keys"])
        self.assertGreaterEqual(status["busy_timeout_ms"], 1000)
        self.assertEqual(status["schema_version"], admin_db.SCHEMA_VERSION)
        self.assertEqual(status["admin_count"], 0)

    def test_first_admin_and_duplicate_block(self) -> None:
        with admin_db.get_connection(self.db_path) as conn:
            with admin_db.write_transaction(conn):
                admin = auth.create_admin_user(
                    conn,
                    username="root_admin",
                    password="Str0ng!Password#1",
                    password_confirm="Str0ng!Password#1",
                    display_name="Root Admin",
                    is_initial=True,
                )
                self.assertEqual(admin["username"], "root_admin")
                self.assertTrue(admin["is_initial_admin"])

            row = admin_db.get_admin_by_username(conn, "root_admin")
            assert row is not None
            self.assertNotEqual(row["password_hash"], "Str0ng!Password#1")
            self.assertTrue(str(row["password_hash"]).startswith("$argon2id$"))

            # Duplicate initial admin must be rejected
            with self.assertRaises(RuntimeError):
                with admin_db.write_transaction(conn):
                    auth.create_admin_user(
                        conn,
                        username="second_initial",
                        password="Str0ng!Password#2",
                        password_confirm="Str0ng!Password#2",
                        is_initial=True,
                    )

    def test_password_policy_and_confirmation(self) -> None:
        with admin_db.get_connection(self.db_path) as conn:
            with self.assertRaises(ValueError):
                auth.create_admin_user(
                    conn,
                    username="alice",
                    password="Str0ng!Password#1",
                    password_confirm="Mismatch!Pass#1",
                    is_initial=True,
                )
            with self.assertRaises(ValueError):
                auth.create_admin_user(
                    conn,
                    username="alice",
                    password="weak",
                    password_confirm="weak",
                    is_initial=True,
                )
            with self.assertRaises(ValueError):
                auth.create_admin_user(
                    conn,
                    username="alice",
                    password="Alice!Password#1",  # contains username
                    password_confirm="Alice!Password#1",
                    is_initial=True,
                )

    def test_concurrent_sqlite_writes(self) -> None:
        def write_audit(i: int) -> None:
            with admin_db.get_connection(self.db_path) as conn:
                with admin_db.write_transaction(conn):
                    admin_db.log_audit(
                        conn,
                        "concurrency.test",
                        actor_username=f"worker-{i}",
                        details=f"event {i}",
                    )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write_audit, range(40)))

        with admin_db.get_connection(self.db_path) as conn:
            total, _ = admin_db.list_audit_logs(conn, limit=100)
        self.assertEqual(total, 40)

    def test_csv_parse_and_summary_qty_change(self) -> None:
        csv_bytes = (ROOT_DIR / "sample_sales.csv").read_bytes()
        data = services.parse_csv(csv_bytes)
        self.assertFalse(data.empty)
        end = data.sale_date.max()
        start = data.sale_date.min()
        summary = services.summary_data(data, start, end)
        self.assertIn("qty_previous_change_pct", summary)
        self.assertIn("previous_change_pct", summary)
        self.assertGreater(summary["total_sales"], 0)

    def test_checkpoint_status_derivation(self) -> None:
        self.assertEqual(services.derive_checkpoint_status({"pipeline_name": "sales_etl_cycle_completed"}), "COMPLETED")
        self.assertEqual(services.derive_checkpoint_status({"pipeline_name": "boh_etl_status_FAILED"}), "FAILED")
        self.assertEqual(services.derive_checkpoint_status({"pipeline_name": "sales_etl_status_NO_NEW_DATA"}), "NO_NEW_DATA")
        self.assertEqual(services.derive_checkpoint_status({"pipeline_name": "user_full_details_pipeline"}), "CHECKPOINT")

    def test_clean_records_handles_jsonb_decimal_and_timestamps(self) -> None:
        import datetime as dt
        import decimal
        import pandas as pd

        df = pd.DataFrame([{
            "amount": decimal.Decimal("12.50"),
            "meta": {"ok": True},
            "tags": ["a", "b"],
            "updated_at": pd.Timestamp("2026-12-28 14:35:10"),
            "sales_date": dt.date(2026, 12, 27),
        }])
        recs = services.clean_records(df)
        self.assertEqual(recs[0]["amount"], 12.5)
        self.assertEqual(recs[0]["meta"], {"ok": True})
        self.assertEqual(recs[0]["tags"], ["a", "b"])
        self.assertEqual(recs[0]["updated_at"], "2026-12-28T14:35:10")
        self.assertEqual(recs[0]["sales_date"], "2026-12-27")


class LiveServerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.port = _free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

        # Seed initial admin directly into isolated test SQLite DB
        admin_db.init_db(_TEST_DB_PATH)
        with admin_db.get_connection(_TEST_DB_PATH) as conn:
            with admin_db.write_transaction(conn):
                auth.create_admin_user(
                    conn,
                    username="testadmin",
                    password="Init!Admin#Password1",
                    password_confirm="Init!Admin#Password1",
                    display_name="Test Admin",
                    is_initial=True,
                )

        env = os.environ.copy()
        env["ADMIN_DB_PATH"] = str(_TEST_DB_PATH)
        env["COOKIE_SECURE"] = "false"
        env["LOGIN_RATE_LIMIT_MAX_PER_USER"] = "4"
        env["LOGIN_RATE_LIMIT_MAX_PER_IP"] = "12"

        cls.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(cls.port),
            ],
            cwd=str(ROOT_DIR),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                r = requests.get(f"{cls.base_url}/api/health", timeout=1)
                if r.status_code == 200:
                    return
            except Exception:
                time.sleep(0.15)
        cls.tearDownClass()
        raise RuntimeError("Uvicorn test server failed to start in time.")

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "proc", None) and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        _TEST_TMPDIR.cleanup()

    def test_01_pages_and_security_headers(self) -> None:
        for path in ("/", "/explorer", "/pipeline", "/admin/settings"):
            r = requests.get(f"{self.base_url}{path}", timeout=5, allow_redirects=False)
            self.assertEqual(r.status_code, 302, path)
            self.assertIn("/login?next=", r.headers.get("Location", ""))
        r_login_page = requests.get(f"{self.base_url}/login", timeout=5)
        self.assertEqual(r_login_page.status_code, 200)
        logo = requests.get(
            f"{self.base_url}/frontend/assets/dashboard-mark.svg", timeout=5
        )
        self.assertEqual(logo.status_code, 200)
        self.assertIn("<svg", logo.text)
        old_login_url = requests.get(
            f"{self.base_url}/admin/login", timeout=5, allow_redirects=False
        )
        self.assertEqual(old_login_url.status_code, 302)
        self.assertEqual(old_login_url.headers.get("Location"), "/login")
        for r in (r_login_page,):
            self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
            self.assertIn("default-src 'self'", r.headers.get("Content-Security-Policy", ""))

        r_health = requests.get(f"{self.base_url}/api/health", timeout=5)
        self.assertEqual(r_health.json(), {"status": "ok"})

    def test_02_protected_routes_reject_unauthenticated(self) -> None:
        for method, path in (
            ("GET", "/api/stores"),
            ("GET", "/api/sales/latest?store_id=-1"),
            ("GET", "/api/sales/summary?start=2026-12-01&end=2026-12-07"),
            ("GET", "/api/sales/osa?start=2026-12-01&end=2026-12-07"),
            ("GET", "/api/etl/checkpoints"),
            ("GET", "/api/explorer/datasets"),
            ("GET", "/api/explorer/columns?table=public.etl_checkpoint"),
            ("GET", "/api/explorer?table=public.etl_checkpoint"),
            ("POST", "/api/refresh"),
            ("GET", "/api/admin/status"),
            ("GET", "/api/admin/settings"),
            ("GET", "/api/admin/sessions"),
            ("GET", "/api/admin/users"),
            ("GET", "/api/admin/audit-logs"),
        ):
            r = requests.request(method, f"{self.base_url}{path}", timeout=5)
            self.assertEqual(r.status_code, 401, path)
            self.assertIn("no-store", r.headers.get("Cache-Control", ""))
        upload = requests.post(
            f"{self.base_url}/api/upload-csv",
            files={"file": ("private.csv", b"private", "text/csv")},
            timeout=5,
        )
        self.assertEqual(upload.status_code, 401)

    def test_03_csv_dashboard_flow(self) -> None:
        session = requests.Session()
        login = session.post(
            f"{self.base_url}/api/auth/login",
            json={"username": "testadmin", "password": "Init!Admin#Password1"},
            timeout=5,
        )
        self.assertEqual(login.status_code, 200)
        csrf = login.json()["csrf_token"]
        csv_path = ROOT_DIR / "sample_sales.csv"
        with csv_path.open("rb") as fh:
            r = session.post(
                f"{self.base_url}/api/upload-csv",
                files={"file": ("sample_sales.csv", fh, "text/csv")},
                headers={config.CSRF_HEADER_NAME: csrf},
                timeout=5,
            )
        self.assertEqual(r.status_code, 200)
        upload_id = r.json()["upload_id"]
        latest = r.json()["latest_date"]
        self.assertTrue(latest)

        r_summary = session.get(
            f"{self.base_url}/api/sales/summary",
            params={"start": "2026-11-01", "end": latest, "upload_id": upload_id},
            timeout=5,
        )
        self.assertEqual(r_summary.status_code, 200)
        payload = r_summary.json()
        self.assertGreater(payload["total_sales"], 0)
        self.assertIn("detail", payload)
        self.assertIn("qty_previous_change_pct", payload)

    def test_04_rate_limiting_blocks_brute_force(self) -> None:
        for _ in range(4):
            r = requests.post(
                f"{self.base_url}/api/auth/login",
                json={"username": "brute_user", "password": "Wrong!Password1"},
                timeout=5,
            )
            self.assertEqual(r.status_code, 401)
        r_blocked = requests.post(
            f"{self.base_url}/api/auth/login",
            json={"username": "brute_user", "password": "Wrong!Password1"},
            timeout=5,
        )
        self.assertEqual(r_blocked.status_code, 429)
        self.assertIn("Retry-After", r_blocked.headers)

    def test_05_full_admin_lifecycle_csrf_theme_password_logout(self) -> None:
        s = requests.Session()
        r_login = s.post(
            f"{self.base_url}/api/auth/login",
            json={"username": "testadmin", "password": "Init!Admin#Password1"},
            timeout=5,
        )
        self.assertEqual(r_login.status_code, 200)
        csrf = r_login.json()["csrf_token"]
        self.assertTrue(csrf)
        self.assertIn(config.SESSION_COOKIE_NAME, s.cookies.get_dict())
        session_cookie = next(
            cookie for cookie in s.cookies if cookie.name == config.SESSION_COOKIE_NAME
        )
        self.assertFalse(session_cookie.secure, "HTTP origins must receive a cookie they can return")

        # Verify /api/auth/me works
        r_me = s.get(f"{self.base_url}/api/auth/me", timeout=5)
        self.assertEqual(r_me.status_code, 200)
        self.assertTrue(r_me.json()["authenticated"])
        for path in ("/", "/explorer", "/pipeline", "/admin/settings"):
            page = s.get(f"{self.base_url}{path}", timeout=5)
            self.assertEqual(page.status_code, 200, path)
            self.assertIn("app.js", page.text)

        # CSRF required on mutating admin endpoints
        r_no_csrf = s.put(
            f"{self.base_url}/api/admin/settings",
            json={"theme": "dark"},
            timeout=5,
        )
        self.assertEqual(r_no_csrf.status_code, 403)

        # Save theme with CSRF
        r_theme = s.put(
            f"{self.base_url}/api/admin/settings",
            json={"theme": "dark"},
            headers={config.CSRF_HEADER_NAME: csrf},
            timeout=5,
        )
        self.assertEqual(r_theme.status_code, 200)
        self.assertEqual(r_theme.json()["theme"], "dark")

        # Verify theme persisted in SQLite
        with admin_db.get_connection(_TEST_DB_PATH) as conn:
            self.assertEqual(admin_db.get_setting(conn, "theme"), "dark")

        # Status endpoint never exposes DATABASE_URL or password
        r_status = s.get(f"{self.base_url}/api/admin/status", timeout=5)
        self.assertEqual(r_status.status_code, 200)
        status_text = r_status.text
        self.assertNotIn("postgresql://", status_text.lower())
        self.assertNotIn("postgresql+psycopg2://", status_text.lower())
        self.assertNotIn("DATABASE_URL", status_text)
        self.assertNotIn("Init!Admin#Password1", status_text)
        self.assertEqual(r_status.json()["sqlite"]["journal_mode"], "WAL")

        # Open a second session to verify change-password revokes other sessions
        s2 = requests.Session()
        r_login2 = s2.post(
            f"{self.base_url}/api/auth/login",
            json={"username": "testadmin", "password": "Init!Admin#Password1"},
            timeout=5,
        )
        self.assertEqual(r_login2.status_code, 200)

        # Wrong current password rejected
        r_bad_pw = s.post(
            f"{self.base_url}/api/auth/change-password",
            json={
                "current_password": "Wrong!Password1",
                "new_password": "New!Strong#Password2",
                "confirm_password": "New!Strong#Password2",
            },
            headers={config.CSRF_HEADER_NAME: csrf},
            timeout=5,
        )
        self.assertEqual(r_bad_pw.status_code, 400)

        # Correct password change succeeds and revokes s2
        r_pw = s.post(
            f"{self.base_url}/api/auth/change-password",
            json={
                "current_password": "Init!Admin#Password1",
                "new_password": "New!Strong#Password2",
                "confirm_password": "New!Strong#Password2",
            },
            headers={config.CSRF_HEADER_NAME: csrf},
            timeout=5,
        )
        self.assertEqual(r_pw.status_code, 200)
        self.assertGreaterEqual(r_pw.json()["revoked_other_sessions"], 1)

        # Second session must now be unauthorized
        r_s2 = s2.get(f"{self.base_url}/api/admin/status", timeout=5)
        self.assertEqual(r_s2.status_code, 401)

        # Create second admin account & block self-disable
        r_new_admin = s.post(
            f"{self.base_url}/api/admin/users",
            json={
                "username": "ops_admin",
                "display_name": "Ops Admin",
                "password": "Ops!Strong#Password3",
                "confirm_password": "Ops!Strong#Password3",
            },
            headers={config.CSRF_HEADER_NAME: csrf},
            timeout=5,
        )
        self.assertEqual(r_new_admin.status_code, 201)

        me_id = r_me.json()["user"]["id"]
        r_self_disable = s.patch(
            f"{self.base_url}/api/admin/users/{me_id}",
            json={"is_active": False},
            headers={config.CSRF_HEADER_NAME: csrf},
            timeout=5,
        )
        self.assertEqual(r_self_disable.status_code, 400)

        # Audit logs exist
        r_audit = s.get(f"{self.base_url}/api/admin/audit-logs", timeout=5)
        self.assertEqual(r_audit.status_code, 200)
        self.assertGreaterEqual(r_audit.json()["count"], 5)

        # Logout revokes session
        r_logout = s.post(
            f"{self.base_url}/api/auth/logout",
            headers={config.CSRF_HEADER_NAME: csrf},
            timeout=5,
        )
        self.assertEqual(r_logout.status_code, 200)
        self.assertEqual(s.get(f"{self.base_url}/api/admin/status", timeout=5).status_code, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
