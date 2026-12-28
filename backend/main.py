"""FastAPI application for the read-only sales dashboard and admin control plane."""
from __future__ import annotations

import datetime as dt
import logging
import os
import platform
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.exc import DatabaseError, OperationalError, TimeoutError as SQLAlchemyTimeoutError

from . import admin_db, auth, config, services

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = ROOT_DIR / "frontend"
STARTED_AT = time.monotonic()
STARTED_AT_ISO = admin_db.utc_now_iso()
DATABASE_ERROR = (
    "Database unavailable. Check DATABASE_URL, VPN/firewall access, and PostgreSQL availability."
)


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=1, max_length=256)
    confirm_password: str = Field(..., min_length=1, max_length=256)


class ProfileUpdateRequest(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=100)


class SettingsUpdateRequest(BaseModel):
    theme: Literal["system", "light", "dark"]


class CreateAdminRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64)
    display_name: str | None = Field(default=None, max_length=100)
    password: str = Field(..., min_length=1, max_length=256)
    confirm_password: str = Field(..., min_length=1, max_length=256)


class UpdateAdminUserRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    is_active: bool | None = None


# ---------------------------------------------------------------------------
# Lifespan & App setup
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        db_path = admin_db.init_db()
        logger.info("Admin SQLite database ready at %s", db_path.name)
    except Exception:
        logger.exception("Failed to initialize admin SQLite database on startup")
    yield


app = FastAPI(
    title="Store Sales & ETL Analytics API",
    version=config.APP_VERSION,
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url=None,
)

cors_origins = config.get_cors_origins()
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", config.CSRF_HEADER_NAME],
    )


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self';",
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "An unexpected server error occurred."},
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def normalize_store_id(store_id: int | None) -> int | None:
    """Treat -1, the frontend's all-stores sentinel, as no store filter."""
    return None if store_id in (None, -1) else store_id


def parse_date_range(start: str, end: str) -> tuple[dt.date, dt.date]:
    start_date, end_date = services.parse_date(start), services.parse_date(end)
    if start_date > end_date:
        raise ValueError("start must be on or before end")
    return start_date, end_date


def database_unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail=DATABASE_ERROR)


def handle_db_error(exc: Exception, context: str) -> HTTPException:
    msg = str(exc).lower()
    if "statement timeout" in msg or "querycanceled" in msg:
        logger.warning("%s hit PostgreSQL statement timeout", context)
        return HTTPException(
            status_code=504,
            detail="Query timed out on PostgreSQL. Try a shorter date range (e.g. 7 days) or retry.",
        )
    logger.warning("%s database error: %s", context, type(exc).__name__)
    return database_unavailable()


# ---------------------------------------------------------------------------
# Existing Read-Only Dashboard Endpoints (preserved)
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/stores")
def stores(_session: auth.SessionContext = Depends(auth.require_admin)) -> dict[str, list[dict]]:
    try:
        return {"stores": services.clean_records(services.load_stores())}
    except Exception as exc:
        logger.warning("Failed to load stores: %s", type(exc).__name__)
        raise database_unavailable() from exc


@app.get("/api/sales/latest")
def sales_latest(
    store_id: int | None = None,
    upload_id: str | None = None,
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict[str, str | None]:
    try:
        if upload_id:
            data = services.get_csv(upload_id)
            latest = data.sale_date.max() if not data.empty else None
        else:
            latest = services.latest_date(normalize_store_id(store_id))
        return {"latest_date": latest.isoformat() if latest else None}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Failed to load latest date: %s", type(exc).__name__)
        raise database_unavailable() from exc


@app.get("/api/sales/summary")
def sales_summary(
    start: str,
    end: str,
    store_id: int | None = None,
    upload_id: str | None = None,
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict:
    try:
        start_date, end_date = parse_date_range(start, end)
        selected_store = normalize_store_id(store_id)

        if upload_id:
            source = services.get_csv(upload_id)
            data = source[
                (source.sale_date >= start_date - dt.timedelta(days=7))
                & (source.sale_date <= end_date)
            ]
        else:
            data = services.load_sales(
                selected_store,
                start_date - dt.timedelta(days=7),
                end_date,
            )

        result = services.summary_data(data, start_date, end_date)
        result["stores_with_data"] = (
            services.clean_records(services.store_totals(start_date, end_date))
            if not upload_id and selected_store is None
            else []
        )
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OperationalError, SQLAlchemyTimeoutError, DatabaseError) as exc:
        raise handle_db_error(exc, "sales_summary") from exc
    except Exception as exc:
        logger.exception("Sales summary failed")
        raise HTTPException(status_code=500, detail="Sales summary query failed.") from exc


@app.get("/api/sales/osa")
def sales_osa(
    start: str,
    end: str,
    store_id: int | None = None,
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict:
    try:
        start_date, end_date = parse_date_range(start, end)
        data = services.osa_data(normalize_store_id(store_id), start_date, end_date)
        if data.empty:
            return {"osa": []}

        data["osa_pct"] = data.apply(
            lambda row: (
                100 * row.actual_units / (row.actual_units + row.lost_units)
                if row.evaluated_hours > 0
                and (row.actual_units + row.lost_units) > 0
                else None
            ),
            axis=1,
        )
        calendar = pd.DataFrame(
            {"osa_date": [date.date() for date in pd.date_range(start_date, end_date)]}
        )
        data = calendar.merge(data, on="osa_date", how="left")
        return {"osa": services.clean_records(data)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OperationalError, SQLAlchemyTimeoutError, DatabaseError) as exc:
        raise handle_db_error(exc, "sales_osa") from exc
    except Exception as exc:
        logger.exception("OSA query failed")
        raise HTTPException(status_code=500, detail="OSA query failed.") from exc


@app.get("/api/etl/checkpoints")
def etl_checkpoints(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict:
    try:
        return services.load_etl_checkpoints(limit=limit, offset=offset)
    except (OperationalError, SQLAlchemyTimeoutError, DatabaseError) as exc:
        raise handle_db_error(exc, "etl_checkpoints") from exc
    except Exception as exc:
        logger.exception("ETL checkpoint query failed")
        raise HTTPException(status_code=500, detail="Could not load ETL checkpoints.") from exc


@app.post("/api/upload-csv")
async def upload_csv(
    file: UploadFile = File(...),
    _session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict:
    try:
        content = await file.read()
        if len(content) > 20 * 1024 * 1024:
            raise ValueError("CSV file exceeds the 20 MB upload limit.")
        token, data = services.save_csv(content)
        return {
            "upload_id": token,
            "filename": Path(file.filename or "upload.csv").name,
            "latest_date": data.sale_date.max().isoformat() if not data.empty else None,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("CSV upload rejected: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="Invalid CSV file format.") from exc


@app.post("/api/refresh")
def refresh(_session: auth.SessionContext = Depends(auth.require_admin_csrf)) -> dict[str, str]:
    services.clear_caches()
    return {"status": "refreshed"}


@app.get("/api/explorer/datasets")
def explorer_datasets(_session: auth.SessionContext = Depends(auth.require_admin)) -> dict[str, list[dict]]:
    try:
        return {"datasets": services.available_tables()}
    except Exception as exc:
        logger.warning("Failed to list explorer datasets: %s", type(exc).__name__)
        raise database_unavailable() from exc


@app.get("/api/explorer/columns")
def explorer_columns(
    table: str,
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict[str, list[dict]]:
    try:
        services.safe_table(table)
        return {"columns": services.clean_records(services.columns_for(table))}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OperationalError, SQLAlchemyTimeoutError, DatabaseError) as exc:
        raise handle_db_error(exc, "explorer_columns") from exc
    except Exception as exc:
        logger.exception("Could not load explorer columns")
        raise HTTPException(status_code=500, detail="Could not load dataset columns.") from exc


@app.get("/api/explorer")
def explorer(
    table: str,
    columns: str = "",
    date_col: str = "",
    start: str = "",
    end: str = "",
    stores: str = "",
    category: str = "",
    brand: str = "",
    search: str = "",
    limit: int = Query(1000, ge=1, le=10000),
    offset: int = Query(0, ge=0),
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict:
    try:
        store_values = [int(value) for value in stores.split(",") if value.strip()]
        start_date = services.parse_date(start) if start else None
        end_date = services.parse_date(end) if end else None
        if start_date and end_date and start_date > end_date:
            raise ValueError("start must be on or before end")
        selected_columns = [column for column in columns.split(",") if column]
        count, rows = services.explorer_query(
            table,
            selected_columns,
            date_col or None,
            start_date,
            end_date,
            store_values,
            category,
            brand,
            search,
            limit,
            offset,
        )
        return {
            "count": count,
            "offset": offset,
            "limit": limit,
            "rows": services.clean_records(rows),
        }
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid explorer parameters: {exc}") from exc
    except (OperationalError, SQLAlchemyTimeoutError, DatabaseError) as exc:
        raise handle_db_error(exc, "explorer") from exc
    except Exception as exc:
        logger.exception("Explorer query failed")
        raise HTTPException(status_code=500, detail="Explorer query failed.") from exc


# ---------------------------------------------------------------------------
# Authentication Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    session = auth.get_optional_session(request)
    if session is None:
        return {"authenticated": False}
    with admin_db.get_connection() as conn:
        user_row = admin_db.get_admin_by_id(conn, session.user_id)
        settings = admin_db.get_all_settings(conn)
    if not user_row or not bool(user_row["is_active"]):
        return {"authenticated": False}
    return {
        "authenticated": True,
        "user": admin_db.serialize_admin(user_row),
        "session": {
            "id": session.session_id,
            "created_at": session.created_at,
            "expires_at": session.expires_at,
        },
        "csrf_token": session.csrf_token,
        "settings": settings,
    }


@app.post("/api/auth/login")
def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    client_ip = auth.get_client_ip(request)
    user_agent = request.headers.get("user-agent")
    admin_db.init_db()
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            try:
                user, raw_token, csrf_token, expires_at = auth.authenticate_admin(
                    conn,
                    payload.username,
                    payload.password,
                    client_ip,
                    user_agent=user_agent,
                )
            except HTTPException:
                # Commit failed-attempt / rate-limit audit records before returning 401/429.
                conn.execute("COMMIT;")
                raise
            settings = admin_db.get_all_settings(conn)
    auth.set_session_cookie(response, request, raw_token, csrf_token)
    return {
        "authenticated": True,
        "user": user,
        "csrf_token": csrf_token,
        "expires_at": expires_at,
        "settings": settings,
    }


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response) -> dict[str, bool]:
    raw_token = request.cookies.get(config.SESSION_COOKIE_NAME)
    session = auth.get_optional_session(request)
    if session is not None:
        auth.require_csrf(request, session)
        with admin_db.get_connection() as conn:
            with admin_db.write_transaction(conn):
                auth.revoke_session_by_token(conn, raw_token)
                admin_db.log_audit(
                    conn,
                    "auth.logout",
                    actor_user_id=session.user_id,
                    actor_username=session.username,
                    ip_address=auth.get_client_ip(request),
                )
    auth.clear_session_cookie(response, request)
    return {"authenticated": False}


@app.post("/api/auth/change-password")
def auth_change_password(
    payload: ChangePasswordRequest,
    request: Request,
    session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict[str, Any]:
    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="New password and confirmation do not match.")
    try:
        auth.validate_password_policy(payload.new_password, session.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if payload.current_password == payload.new_password:
        raise HTTPException(
            status_code=400, detail="New password must be different from your current password."
        )

    client_ip = auth.get_client_ip(request)
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            row = admin_db.get_admin_by_id(conn, session.user_id)
            if not row or not auth.verify_password(str(row["password_hash"]), payload.current_password):
                admin_db.log_audit(
                    conn,
                    "auth.password_change_failed",
                    actor_user_id=session.user_id,
                    actor_username=session.username,
                    details="Current password verification failed",
                    ip_address=client_ip,
                )
                conn.execute("COMMIT;")
                raise HTTPException(status_code=400, detail="Current password is incorrect.")

            now_iso = admin_db.utc_now_iso()
            new_hash = auth.hash_password(payload.new_password)
            conn.execute(
                """
                UPDATE admin_users
                SET password_hash = ?, password_changed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_hash, now_iso, now_iso, session.user_id),
            )
            revoked = auth.revoke_other_sessions(conn, session.user_id, session.session_id)
            admin_db.log_audit(
                conn,
                "auth.password_changed",
                actor_user_id=session.user_id,
                actor_username=session.username,
                details=f"Revoked {revoked} other active session(s)",
                ip_address=client_ip,
            )
    return {"status": "password_updated", "revoked_other_sessions": revoked}


# ---------------------------------------------------------------------------
# Protected Admin API Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/admin/status")
def admin_status(
    session: auth.SessionContext = Depends(auth.require_admin),
) -> dict[str, Any]:
    uptime_seconds = int(time.monotonic() - STARTED_AT)
    return {
        "application": {
            "name": config.APP_NAME,
            "version": config.APP_VERSION,
            "started_at": STARTED_AT_ISO,
            "uptime_seconds": uptime_seconds,
            "python_version": platform.python_version(),
            "worker_pid": os.getpid(),
            "session_ttl_hours": config.get_session_ttl_hours(),
            "cookie_secure_mode": config.get_cookie_secure_mode(),
        },
        "postgres": services.get_postgres_status(),
        "sqlite": admin_db.get_sqlite_status(),
        "current_user": session.username,
    }


@app.get("/api/admin/settings")
def admin_get_settings(
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict[str, Any]:
    with admin_db.get_connection() as conn:
        settings = admin_db.get_all_settings(conn)
    return {
        "theme": settings.get("theme", config.DEFAULT_THEME),
        "settings": settings,
    }


@app.put("/api/admin/settings")
def admin_update_settings(
    payload: SettingsUpdateRequest,
    request: Request,
    session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict[str, Any]:
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            admin_db.set_setting(conn, "theme", payload.theme, updated_by=session.user_id)
            admin_db.log_audit(
                conn,
                "settings.updated",
                actor_user_id=session.user_id,
                actor_username=session.username,
                target="theme",
                details=f"Set default theme to {payload.theme}",
                ip_address=auth.get_client_ip(request),
            )
            settings = admin_db.get_all_settings(conn)
    return {"theme": payload.theme, "settings": settings}


@app.patch("/api/admin/profile")
def admin_update_profile(
    payload: ProfileUpdateRequest,
    request: Request,
    session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict[str, Any]:
    display_name = payload.display_name.strip()
    if not display_name:
        raise HTTPException(status_code=400, detail="Display name cannot be empty.")
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            conn.execute(
                "UPDATE admin_users SET display_name = ?, updated_at = ? WHERE id = ?",
                (display_name[:100], admin_db.utc_now_iso(), session.user_id),
            )
            admin_db.log_audit(
                conn,
                "profile.updated",
                actor_user_id=session.user_id,
                actor_username=session.username,
                target=session.username,
                details="Updated display name",
                ip_address=auth.get_client_ip(request),
            )
            row = admin_db.get_admin_by_id(conn, session.user_id)
    assert row is not None
    return {"user": admin_db.serialize_admin(row)}


@app.get("/api/admin/sessions")
def admin_list_sessions(
    session: auth.SessionContext = Depends(auth.require_admin),
) -> dict[str, Any]:
    with admin_db.get_connection() as conn:
        sessions = auth.list_user_sessions(conn, session.user_id, session.session_id)
    return {"sessions": sessions}


@app.post("/api/admin/sessions/revoke-others")
def admin_revoke_other_sessions(
    request: Request,
    session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict[str, int]:
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            revoked = auth.revoke_other_sessions(conn, session.user_id, session.session_id)
            admin_db.log_audit(
                conn,
                "sessions.revoked_others",
                actor_user_id=session.user_id,
                actor_username=session.username,
                details=f"Revoked {revoked} session(s)",
                ip_address=auth.get_client_ip(request),
            )
    return {"revoked": revoked}


@app.delete("/api/admin/sessions/{session_id}")
def admin_revoke_session(
    session_id: str,
    request: Request,
    session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict[str, str]:
    if session_id == session.session_id:
        raise HTTPException(status_code=400, detail="Use logout to end the current session.")
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            cur = conn.execute(
                "DELETE FROM admin_sessions WHERE id = ? AND user_id = ?",
                (session_id, session.user_id),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Session not found.")
            admin_db.log_audit(
                conn,
                "sessions.revoked",
                actor_user_id=session.user_id,
                actor_username=session.username,
                target=session_id,
                ip_address=auth.get_client_ip(request),
            )
    return {"status": "revoked"}


@app.get("/api/admin/users")
def admin_list_users(
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict[str, Any]:
    with admin_db.get_connection() as conn:
        users = admin_db.list_admins(conn)
    return {"users": users}


@app.post("/api/admin/users", status_code=201)
def admin_create_user(
    payload: CreateAdminRequest,
    request: Request,
    session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict[str, Any]:
    try:
        with admin_db.get_connection() as conn:
            with admin_db.write_transaction(conn):
                user = auth.create_admin_user(
                    conn,
                    username=payload.username,
                    password=payload.password,
                    password_confirm=payload.confirm_password,
                    display_name=payload.display_name,
                    is_initial=False,
                    actor_user_id=session.user_id,
                    actor_username=session.username,
                    ip_address=auth.get_client_ip(request),
                )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": user}


@app.patch("/api/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    payload: UpdateAdminUserRequest,
    request: Request,
    session: auth.SessionContext = Depends(auth.require_admin_csrf),
) -> dict[str, Any]:
    with admin_db.get_connection() as conn:
        with admin_db.write_transaction(conn):
            row = admin_db.get_admin_by_id(conn, user_id)
            if not row:
                raise HTTPException(status_code=404, detail="Admin account not found.")

            new_display = (
                payload.display_name.strip()[:100]
                if payload.display_name is not None and payload.display_name.strip()
                else row["display_name"]
            )
            new_active = int(payload.is_active) if payload.is_active is not None else int(row["is_active"])

            if payload.is_active is False:
                if user_id == session.user_id:
                    raise HTTPException(
                        status_code=400, detail="You cannot disable your own active account."
                    )
                if bool(row["is_active"]) and admin_db.count_active_admins(conn) <= 1:
                    raise HTTPException(
                        status_code=400, detail="At least one active admin account must remain."
                    )

            conn.execute(
                """
                UPDATE admin_users
                SET display_name = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_display, new_active, admin_db.utc_now_iso(), user_id),
            )
            if not new_active:
                auth.revoke_all_sessions_for_user(conn, user_id)
            admin_db.log_audit(
                conn,
                "admin.updated",
                actor_user_id=session.user_id,
                actor_username=session.username,
                target=str(row["username"]),
                details=f"active={bool(new_active)}",
                ip_address=auth.get_client_ip(request),
            )
            updated = admin_db.get_admin_by_id(conn, user_id)
    assert updated is not None
    return {"user": admin_db.serialize_admin(updated)}


@app.get("/api/admin/audit-logs")
def admin_audit_logs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _session: auth.SessionContext = Depends(auth.require_admin),
) -> dict[str, Any]:
    with admin_db.get_connection() as conn:
        total, logs = admin_db.list_audit_logs(conn, limit=limit, offset=offset)
    return {"count": total, "limit": limit, "offset": offset, "logs": logs}


# ---------------------------------------------------------------------------
# Frontend Page Routes & Static Assets
# ---------------------------------------------------------------------------

@app.get("/")
@app.get("/explorer")
@app.get("/pipeline")
@app.get("/admin")
@app.get("/admin/settings")
def spa_pages(request: Request):
    if auth.get_optional_session(request) is None:
        from urllib.parse import quote

        next_path = request.url.path
        if request.url.query:
            next_path += f"?{request.url.query}"
        return RedirectResponse(
            url=f"/admin/login?next={quote(next_path, safe='')}",
            status_code=302,
        )
    return FileResponse(
        FRONTEND_DIR / "index.html",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/login")
def login_redirect() -> RedirectResponse:
    return RedirectResponse(url="/admin/login", status_code=302)


@app.get("/admin/login")
def admin_login_page() -> FileResponse:
    return FileResponse(
        FRONTEND_DIR / "login.html",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


app.mount("/frontend", StaticFiles(directory=FRONTEND_DIR), name="frontend")
