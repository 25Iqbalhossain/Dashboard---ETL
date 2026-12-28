"""Read-only database and CSV services shared by the REST API."""
from __future__ import annotations

import datetime as dt
import decimal
import logging
import math
import os
import time
import uuid
from collections.abc import Iterator
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

# All database objects and columns live in this settings section.
SALES_TABLE = "public.sales_transaction_events"
STORE_TABLE = "vrm.dim_store"
STOCK_TABLE = "public.store_boh_inventory"
OSA_TABLE = "vrm.agg_store_sku_daily"
COL_STORE_ID = "store_id"
COL_DATE = "sales_date"
COL_DEPARTMENT = "category_name"
COL_PRODUCT = "sku"
COL_QTY = "total_qty_sold"
COL_AMOUNT = "total_revenue"
COL_STORE_NAME = "store_name"
COL_OSA_ACTUAL = "actual_units"
COL_OSA_EXPECTED = "expected_units"
COL_OSA_LOST = "lost_units"
COL_OSA_EVALUATED_HOURS = "evaluated_hours"
EXPLORER_TABLES = {
    "Sales transactions": SALES_TABLE,
    "Stock": STOCK_TABLE,
    "Product profile": "public.product_profile",
    "Product location": "public.product_location_profile",
    "Vendors": "public.vendor_master",
    "Stores": STORE_TABLE,
    "Departments": "public.department_master",
    "Districts": "public.district_master",
    "Regions": "public.region_master",
    "Daily sales summary": OSA_TABLE,
    "Sync checkpoints": "public.etl_checkpoint",
}
EXCLUDED_TABLES = {"public.user", "public.users", "public.customer", "public.customers",
                   "public.user_profile", "public.personal_data"}
CSV_COLUMNS = ["Sales Date", "Department", "Products Sold (Unique)",
               "Total Qty Sold", "Total Sales Amount"]
SALES_SUMMARY_COLUMNS = ["sale_date", "department", "products", "qty", "amount"]
OSA_COLUMNS = ["osa_date", "actual_units", "expected_units", "lost_units", "evaluated_hours"]
QUERY_TIMEOUT_MS = 60_000
RUNTIME_QUERY_DAYS = 31


@lru_cache(maxsize=1)
def get_engine():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=4,
        max_overflow=2,
        pool_timeout=15,
        connect_args={
            "connect_timeout": 10,
            "options": f"-c default_transaction_read_only=on -c statement_timeout={QUERY_TIMEOUT_MS}",
        },
    )


def run_query(sql: str, params: dict[str, Any] | None = None) -> pd.DataFrame:
    if not sql.lstrip().upper().startswith("SELECT"):
        raise RuntimeError("Only SELECT statements are allowed by the read-only data service.")
    with get_engine().connect() as conn:
        return pd.read_sql(text(sql), conn, params=params or {})


def date_chunks(start: dt.date, end: dt.date, chunk_days: int = 7) -> Iterator[tuple[dt.date, dt.date]]:
    """Yield inclusive date windows for bounded database reads."""
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + dt.timedelta(days=chunk_days - 1))
        yield cursor, chunk_end
        cursor = chunk_end + dt.timedelta(days=1)


def query_windows(start: dt.date, end: dt.date) -> Iterator[tuple[dt.date, dt.date]]:
    """Use one indexed read for normal dashboard ranges and chunk long reads."""
    if (end - start).days + 1 <= RUNTIME_QUERY_DAYS:
        yield start, end
        return
    yield from date_chunks(start, end)


def store_filter(store_id: int | None) -> tuple[str, dict[str, Any]]:
    if store_id is None:
        return "", {}
    return " AND store_id=:store_id", {"store_id": store_id}


def concat_frames(frames: list[pd.DataFrame], columns: list[str]) -> pd.DataFrame:
    if not frames:
        return pd.DataFrame(columns=columns)
    return pd.concat(frames, ignore_index=True)


def safe_table(table: str) -> str:
    if table not in EXPLORER_TABLES.values() or table.lower() in EXCLUDED_TABLES:
        raise ValueError("Table is not available.")
    schema, name = table.split(".", 1)
    return f'"{schema}"."{name}"'


def parse_date(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid date: {value}") from exc


def clean_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    if df.empty:
        return []
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            series = out[col]
            non_null = series.dropna()
            has_time = False
            if not non_null.empty:
                try:
                    has_time = bool(
                        (non_null.dt.hour != 0).any()
                        or (non_null.dt.minute != 0).any()
                        or (non_null.dt.second != 0).any()
                    )
                except Exception:
                    has_time = False
            fmt = "%Y-%m-%dT%H:%M:%S" if has_time else "%Y-%m-%d"
            out[col] = series.dt.strftime(fmt)
    out = out.astype(object)

    def json_value(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, (dict, list)):
            return value
        if isinstance(value, decimal.Decimal):
            if not value.is_finite():
                return None
            return float(value)
        if isinstance(value, uuid.UUID):
            return str(value)
        if isinstance(value, dt.datetime):
            return value.isoformat(timespec="seconds")
        if isinstance(value, (dt.date, dt.time)):
            return value.isoformat()
        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            return str(value)
        if isinstance(value, (float, int)) and not isinstance(value, bool) and not math.isfinite(value):
            return None
        if hasattr(value, "item"):
            return value.item()
        return value

    return [
        {column: json_value(value) for column, value in row.items()}
        for row in out.to_dict(orient="records")
    ]


def parse_csv(content: bytes) -> pd.DataFrame:
    raw = pd.read_csv(BytesIO(content), dtype=str, encoding="utf-8-sig")
    raw.columns = [c.strip() for c in raw.columns]
    missing = [c for c in CSV_COLUMNS if c not in raw.columns]
    if missing:
        raise ValueError("Missing columns: " + ", ".join(missing))
    out = pd.DataFrame(
        {
            "sale_date": pd.to_datetime(
                raw[CSV_COLUMNS[0]].str.strip(),
                format="%m/%d/%Y",
                errors="coerce",
            ),
            "department": raw[CSV_COLUMNS[1]].fillna("UNKNOWN").str.strip(),
        }
    )
    for col, source in zip(("products", "qty", "amount"), CSV_COLUMNS[2:]):
        out[col] = pd.to_numeric(raw[source].str.replace(",", "", regex=False), errors="coerce")
    if out.isna().any(axis=None):
        raise ValueError("CSV contains invalid dates or numeric values.")
    out["sale_date"] = out.sale_date.dt.date
    return out.groupby(
        ["sale_date", "department"], as_index=False
    )[["products", "qty", "amount"]].sum()


CSV_UPLOADS: dict[str, pd.DataFrame] = {}


def save_csv(content: bytes) -> tuple[str, pd.DataFrame]:
    data = parse_csv(content)
    token = uuid.uuid4().hex
    CSV_UPLOADS[token] = data
    return token, data


def get_csv(token: str) -> pd.DataFrame:
    try:
        return CSV_UPLOADS[token]
    except KeyError as exc:
        raise ValueError("CSV upload has expired or does not exist.") from exc


@lru_cache(maxsize=256)
def load_stores() -> pd.DataFrame:
    return run_query(f"SELECT store_id, store_name FROM {safe_table(STORE_TABLE)} ORDER BY store_id")


@lru_cache(maxsize=256)
def latest_date(store_id: int | None) -> dt.date | None:
    clause, params = store_filter(store_id)
    df = run_query(
        f"SELECT MAX(sales_date) AS d FROM {safe_table(SALES_TABLE)} WHERE 1=1{clause}",
        params,
    )
    value = df.d.iloc[0]
    return None if pd.isna(value) else pd.Timestamp(value).date()


@lru_cache(maxsize=512)
def _sales_chunk(store_id: int | None, start_iso: str, end_iso: str) -> pd.DataFrame:
    start, end = parse_date(start_iso), parse_date(end_iso)
    clause, store_params = store_filter(store_id)
    params = {"start": start, "end_excl": end + dt.timedelta(days=1), **store_params}
    df = run_query(
        f"""SELECT sales_date AS sale_date,
        COALESCE(category_name, 'UNKNOWN') AS department,
        COUNT(DISTINCT sku) AS products,
        COALESCE(SUM(total_qty_sold), 0) AS qty,
        COALESCE(SUM(total_revenue), 0) AS amount
        FROM {safe_table(SALES_TABLE)}
        WHERE sales_date >= :start AND sales_date < :end_excl{clause}
        GROUP BY 1, 2""",
        params,
    )
    df["sale_date"] = pd.to_datetime(df["sale_date"]).dt.date
    for col in ("products", "qty", "amount"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    return df


def load_sales(store_id: int | None, start: dt.date, end: dt.date) -> pd.DataFrame:
    chunks = [
        _sales_chunk(store_id, chunk_start.isoformat(), chunk_end.isoformat())
        for chunk_start, chunk_end in query_windows(start, end)
    ]
    return concat_frames(chunks, SALES_SUMMARY_COLUMNS).sort_values(
        ["sale_date", "amount"], ascending=[True, False]
    )


@lru_cache(maxsize=256)
def _store_totals_chunk(start_iso: str, end_iso: str) -> pd.DataFrame:
    chunk_start, chunk_end = parse_date(start_iso), parse_date(end_iso)
    return run_query(
        f"""SELECT store_id, MAX(store_name) AS store_name,
            COALESCE(SUM(total_revenue), 0) AS amount,
            COALESCE(SUM(total_qty_sold), 0) AS qty
            FROM {safe_table(SALES_TABLE)}
            WHERE sales_date >= :start AND sales_date < :end_excl
            GROUP BY store_id""",
        {"start": chunk_start, "end_excl": chunk_end + dt.timedelta(days=1)},
    )


def store_totals(start: dt.date, end: dt.date) -> pd.DataFrame:
    chunks = [
        _store_totals_chunk(chunk_start.isoformat(), chunk_end.isoformat())
        for chunk_start, chunk_end in query_windows(start, end)
    ]
    out = concat_frames(chunks, ["store_id", "store_name", "amount", "qty"])
    if out.empty:
        return out
    return (
        out.groupby(["store_id", "store_name"], as_index=False, dropna=False)[["amount", "qty"]]
        .sum()
        .sort_values("amount", ascending=False)
    )


@lru_cache(maxsize=512)
def _osa_chunk(store_id: int | None, start_iso: str, end_iso: str) -> pd.DataFrame:
    start, end = parse_date(start_iso), parse_date(end_iso)
    clause, store_params = store_filter(store_id)
    params = {"start": start, "end_excl": end + dt.timedelta(days=1), **store_params}
    return run_query(
        f"""SELECT sales_date AS osa_date,
        SUM(actual_units) AS actual_units, SUM(expected_units) AS expected_units,
        SUM(lost_units) AS lost_units, SUM(evaluated_hours) AS evaluated_hours
        FROM {safe_table(OSA_TABLE)}
        WHERE sales_date >= :start AND sales_date < :end_excl{clause}
        GROUP BY sales_date""",
        params,
    )


def osa_data(store_id: int | None, start: dt.date, end: dt.date) -> pd.DataFrame:
    chunks = [
        _osa_chunk(store_id, chunk_start.isoformat(), chunk_end.isoformat())
        for chunk_start, chunk_end in query_windows(start, end)
    ]
    return concat_frames(chunks, OSA_COLUMNS).sort_values("osa_date")


def clear_caches() -> None:
    load_stores.cache_clear()
    latest_date.cache_clear()
    _sales_chunk.cache_clear()
    _store_totals_chunk.cache_clear()
    _osa_chunk.cache_clear()
    _available_tables_cached.cache_clear()
    _columns_for_cached.cache_clear()


@lru_cache(maxsize=1)
def _available_tables_cached() -> tuple[tuple[str, str], ...]:
    catalog = run_query("SELECT schemaname, tablename FROM pg_catalog.pg_tables WHERE schemaname IN ('public','vrm')")
    present = {f"{row.schemaname}.{row.tablename}" for row in catalog.itertuples()}
    return tuple(
        (label, table)
        for label, table in EXPLORER_TABLES.items()
        if table in present and table.lower() not in EXCLUDED_TABLES
    )


def available_tables() -> list[dict[str, str]]:
    return [{"label": label, "table": table} for label, table in _available_tables_cached()]


@lru_cache(maxsize=64)
def _columns_for_cached(table: str) -> tuple[tuple[str, str], ...]:
    schema, name = table.split(".", 1)
    df = run_query("""SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema=:schema AND table_name=:name
        ORDER BY ordinal_position""", {"schema": schema, "name": name})
    return tuple((str(r.column_name), str(r.data_type)) for r in df.itertuples())


def columns_for(table: str) -> pd.DataFrame:
    return pd.DataFrame(_columns_for_cached(table), columns=["column_name", "data_type"])


def explorer_query(table: str, columns: list[str], date_col: str | None,
                   start: dt.date | None, end: dt.date | None,
                   stores: list[int], category: str, brand: str, search: str,
                   limit: int, offset: int = 0) -> tuple[int, pd.DataFrame]:
    table_sql = safe_table(table)
    metadata = columns_for(table)
    allowed = set(metadata.column_name.tolist())
    if not columns:
        columns = metadata.column_name.tolist()[:8]
    if any(col not in allowed for col in columns):
        raise ValueError("One or more selected columns are not available.")
    if date_col and date_col not in allowed:
        raise ValueError("Invalid date column.")
    filters: list[str] = []
    params: dict[str, Any] = {}
    if date_col and start and end:
        filters.extend([f'"{date_col}" >= :dstart', f'"{date_col}" < :dend'])
        params.update(dstart=start, dend=end + dt.timedelta(days=1))
    if stores and "store_id" in allowed:
        placeholders = []
        for i, value in enumerate(stores):
            key = f"store_{i}"
            placeholders.append(f":{key}")
            params[key] = value
        filters.append('"store_id" IN (' + ','.join(placeholders) + ')')
    category_col = next((c for c in ("category_name", "category", "department") if c in allowed), None)
    if category and category_col:
        filters.append(f'"{category_col}" ILIKE :category')
        params["category"] = f"%{category}%"
    if brand and "brand" in allowed:
        filters.append('"brand" ILIKE :brand')
        params["brand"] = f"%{brand}%"
    if search:
        searchable = [
            c for c in (
                "sku", "product_name", "store_name", "brand", "name",
                "status", "sync_status", "pipeline_name", "table_name",
                "job_name", "entity_name", "error_message",
            )
            if c in allowed
        ]
        if searchable:
            filters.append("(" + " OR ".join(f'CAST("{c}" AS text) ILIKE :search' for c in searchable) + ")")
            params["search"] = f"%{search}%"
    where = f" WHERE {' AND '.join(filters)}" if filters else ""
    count = int(run_query(f"SELECT COUNT(*) AS n FROM {table_sql}{where}", params).n.iloc[0])
    projection = ",".join(f'"{column}"' for column in columns)
    order = f' ORDER BY "{date_col}" DESC' if date_col else ""
    safe_limit = max(1, min(limit, 10000))
    safe_offset = max(0, offset)
    rows = run_query(
        f"SELECT {projection} FROM {table_sql}{where}{order} LIMIT :limit OFFSET :offset",
        {**params, "limit": safe_limit, "offset": safe_offset},
    )
    return count, rows


def derive_checkpoint_status(row: dict[str, Any]) -> str | None:
    """Derive ETL status strictly from existing checkpoint columns (never fabricates data)."""
    for key in ("status", "sync_status", "run_status", "job_status", "pipeline_status", "state"):
        if key in row and row[key] is not None and str(row[key]).strip():
            return str(row[key]).strip().upper()
    name = str(row.get("pipeline_name") or "").upper()
    if not name:
        return None
    if "NO_NEW_DATA" in name or "NO DATA" in name:
        return "NO_NEW_DATA"
    if "FAILED" in name or "FAILURE" in name or "ERROR" in name:
        return "FAILED"
    if "RUNNING" in name or "IN_PROGRESS" in name:
        return "RUNNING"
    if "COMPLETED" in name or "COMPLETE" in name or "SUCCESS" in name:
        return "COMPLETED"
    return "CHECKPOINT"


def load_etl_checkpoints(limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """Read ETL checkpoint rows from public.etl_checkpoint (read-only, single data query)."""
    table = "public.etl_checkpoint"
    present_tables = {entry["table"] for entry in available_tables()}
    if table not in present_tables:
        return {"available": False, "count": 0, "columns": [], "rows": []}
    metadata = columns_for(table)
    columns = metadata.column_name.tolist()
    order_col = next(
        (
            candidate
            for candidate in (
                "updated_at", "completed_at", "last_run_at",
                "started_at", "created_at", "last_processed_date",
                "checkpoint_date", "sales_date",
            )
            if candidate in columns
        ),
        None,
    )
    table_sql = safe_table(table)
    order_sql = f' ORDER BY "{order_col}" DESC NULLS LAST' if order_col else ""
    projection = ", ".join(f'"{col}"' for col in columns)
    safe_limit = max(1, min(limit, 500))
    safe_offset = max(0, offset)
    df = run_query(
        f"SELECT {projection}, COUNT(*) OVER() AS __total_count FROM {table_sql}{order_sql} LIMIT :limit OFFSET :offset",
        {"limit": safe_limit, "offset": safe_offset},
    )
    if df.empty:
        return {"available": True, "count": 0, "columns": columns, "rows": []}
    total_count = int(df["__total_count"].iloc[0])
    df = df.drop(columns=["__total_count"])
    records = clean_records(df)
    has_status_col = any(
        c.lower() in ("status", "sync_status", "run_status", "job_status", "pipeline_status", "state")
        for c in columns
    )
    if not has_status_col:
        enriched = []
        for rec in records:
            ordered: dict[str, Any] = {}
            if "pipeline_name" in rec:
                ordered["pipeline_name"] = rec["pipeline_name"]
                ordered["status"] = derive_checkpoint_status(rec)
            for k, v in rec.items():
                if k != "pipeline_name":
                    ordered[k] = v
            if "status" not in ordered:
                ordered["status"] = derive_checkpoint_status(rec)
            enriched.append(ordered)
        records = enriched
        columns = list(records[0].keys()) if records else columns
    return {
        "available": True,
        "count": total_count,
        "columns": columns,
        "rows": records,
    }


def get_postgres_status() -> dict[str, Any]:
    """Return safe PostgreSQL connectivity status without exposing credentials or URLs."""
    configured = bool(os.getenv("DATABASE_URL"))
    if not configured:
        return {"status": "not_configured", "read_only": True}
    start = time.perf_counter()
    try:
        df = run_query(
            "SELECT current_setting('transaction_read_only') AS ro, "
            "split_part(version(), ' ', 1) || ' ' || split_part(version(), ' ', 2) AS ver"
        )
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        read_only = str(df.ro.iloc[0]).lower() == "on" if not df.empty else True
        engine_version = str(df.ver.iloc[0]) if not df.empty else "PostgreSQL"
        return {
            "status": "connected",
            "read_only": read_only,
            "latency_ms": latency_ms,
            "engine": engine_version,
        }
    except Exception:
        logging.getLogger(__name__).warning("PostgreSQL status check failed")
        return {
            "status": "unavailable",
            "read_only": True,
            "latency_ms": round((time.perf_counter() - start) * 1000, 1),
        }


def empty_summary() -> dict[str, Any]:
    return {
        "daily": [],
        "departments": [],
        "detail": [],
        "warnings": ["No sales in this date range."],
        "latest_date": None,
        "total_sales": 0,
        "average_per_day": 0,
        "daily_sales": 0,
        "daily_qty": 0,
        "previous_change_pct": None,
        "qty_previous_change_pct": None,
        "week_change_pct": None,
    }


def percentage_change(
    daily: pd.DataFrame,
    latest: dt.date | None,
    field: str,
    comparison_date: dt.date | None,
) -> float | None:
    if not latest or comparison_date not in daily.index:
        return None
    comparison_value = daily.at[comparison_date, field]
    if pd.isna(comparison_value) or comparison_value == 0:
        return None
    latest_value = daily.at[latest, field]
    return float((latest_value - comparison_value) / abs(comparison_value) * 100)


def summary_data(data: pd.DataFrame, start: dt.date, end: dt.date) -> dict[str, Any]:
    in_range = data[(data.sale_date >= start) & (data.sale_date <= end)].copy()
    if in_range.empty:
        return empty_summary()

    dates = [date.date() for date in pd.date_range(start, end)]
    daily = data.groupby("sale_date")[["qty", "amount"]].sum().reindex(dates)
    latest = in_range.sale_date.max()
    previous = latest - dt.timedelta(days=1)
    week_ago = latest - dt.timedelta(days=7)

    department_totals = (
        in_range.groupby("department")["amount"]
        .sum()
        .reset_index(name="amount")
    )
    department_daily = (
        data[data.sale_date.isin([previous, latest])]
        .pivot_table(
            index="department",
            columns="sale_date",
            values="amount",
            aggfunc="sum",
        )
        .reindex(columns=[previous, latest])
        .fillna(0)
    )
    departments = department_totals.merge(
        department_daily.rename(columns={previous: "previous", latest: "current"})
        .reset_index(),
        on="department",
        how="left",
    )
    departments["change"] = departments["current"] - departments["previous"]

    warnings = []
    missing_days = [date.isoformat() for date in dates if pd.isna(daily.at[date, "amount"])]
    if missing_days:
        warnings.append("Missing days: " + ", ".join(missing_days))
    values = daily.amount.dropna()
    if len(values) and (values < values.median() * 0.6).any():
        warnings.append("One or more days are unusually low compared with the median.")

    total_sales = float(in_range.amount.sum())
    return {
        "daily": clean_records(daily.reset_index(names="sale_date")),
        "departments": clean_records(departments.sort_values("amount", ascending=False)),
        "detail": clean_records(
            in_range.sort_values(["sale_date", "amount"], ascending=[True, False])
        ),
        "warnings": warnings,
        "latest_date": latest.isoformat(),
        "total_sales": total_sales,
        "average_per_day": float(total_sales / max(1, (end - start).days + 1)),
        "daily_sales": float(daily.at[latest, "amount"]),
        "daily_qty": float(daily.at[latest, "qty"]),
        "previous_change_pct": percentage_change(daily, latest, "amount", previous),
        "qty_previous_change_pct": percentage_change(daily, latest, "qty", previous),
        "week_change_pct": percentage_change(daily, latest, "amount", week_ago),
    }
