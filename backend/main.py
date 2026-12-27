"""FastAPI application for the read-only sales dashboard."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError

from . import services

ROOT_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = ROOT_DIR / "frontend"
DATABASE_ERROR = "Database unavailable. Check DATABASE_URL, VPN/firewall access, and PostgreSQL availability."

app = FastAPI(title="Store Sales API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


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


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/stores")
def stores() -> dict[str, list[dict]]:
    try:
        return {"stores": services.clean_records(services.load_stores())}
    except Exception as exc:
        raise database_unavailable() from exc


@app.get("/api/sales/latest")
def sales_latest(store_id: int | None = None, upload_id: str | None = None) -> dict[str, str | None]:
    try:
        if upload_id:
            data = services.get_csv(upload_id)
            latest = data.sale_date.max() if not data.empty else None
        else:
            latest = services.latest_date(normalize_store_id(store_id))
        return {"latest_date": latest.isoformat() if latest else None}
    except Exception as exc:
        raise database_unavailable() from exc


@app.get("/api/sales/summary")
def sales_summary(
    start: str,
    end: str,
    store_id: int | None = None,
    upload_id: str | None = None,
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
    except OperationalError as exc:
        raise database_unavailable() from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Sales summary failed: {exc}") from exc


@app.get("/api/sales/osa")
def sales_osa(start: str, end: str, store_id: int | None = None) -> dict:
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
    except OperationalError as exc:
        raise database_unavailable() from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"OSA query failed: {exc}") from exc


@app.post("/api/upload-csv")
async def upload_csv(file: UploadFile = File(...)) -> dict:
    try:
        token, data = services.save_csv(await file.read())
        return {
            "upload_id": token,
            "filename": file.filename,
            "latest_date": data.sale_date.max().isoformat() if not data.empty else None,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/refresh")
def refresh() -> dict[str, str]:
    services.clear_caches()
    return {"status": "refreshed"}


@app.get("/api/explorer/datasets")
def explorer_datasets() -> dict[str, list[dict]]:
    try:
        return {"datasets": services.available_tables()}
    except Exception as exc:
        raise database_unavailable() from exc


@app.get("/api/explorer/columns")
def explorer_columns(table: str) -> dict[str, list[dict]]:
    try:
        services.safe_table(table)
        return {"columns": services.clean_records(services.columns_for(table))}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OperationalError as exc:
        raise database_unavailable() from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not load columns: {exc}") from exc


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
) -> dict:
    try:
        store_values = [int(value) for value in stores.split(",") if value.strip()]
        start_date = services.parse_date(start) if start else None
        end_date = services.parse_date(end) if end else None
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
        )
        return {"count": count, "rows": services.clean_records(rows)}
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Explorer query failed: {exc}") from exc
    except OperationalError as exc:
        raise database_unavailable() from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Explorer query failed: {exc}") from exc


@app.get("/")
def index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


app.mount("/frontend", StaticFiles(directory=FRONTEND_DIR), name="frontend")
