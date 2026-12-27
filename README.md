# Store Sales Analytics Dashboard

A read-only retail analytics dashboard with a FastAPI backend and a custom HTML5, CSS3, and vanilla JavaScript frontend. The browser never receives database credentials and the application does not call the source REST APIs.

## Project description

This project is a secure retail sales analytics dashboard for monitoring store and department performance. It provides daily sales trends, product quantities, total revenue, department rankings, store comparisons, on-shelf availability (OSA), detailed sales records, and a controlled data explorer through a single browser-based interface.

The application uses FastAPI and PostgreSQL on the backend, with a lightweight HTML5, CSS3, and vanilla JavaScript frontend. Database access is strictly read-only: all runtime database operations are parameterized `SELECT` queries, database sessions use PostgreSQL read-only mode, and the application never inserts, updates, deletes, or creates database objects. Results are aggregated efficiently by date, store, and department, cached during runtime, and refreshed only when the user requests new data.

The dashboard can read live data from the approved PostgreSQL tables or analyze a validated CSV upload for offline testing. Sensitive database credentials remain on the server, while the frontend communicates only with the backend API. This design keeps the project suitable for operational reporting, read-only business intelligence, and safe exploration of approved retail datasets.

## Quick start on Windows

1. Install Python 3.10 or newer.
2. Double-click `run_windows.bat`.
3. On the first run, edit `.env` when Notepad opens and set `DATABASE_URL`.
4. Run the batch file again and open <http://127.0.0.1:8501>.

The database URL format is:

```text
postgresql+psycopg2://USERNAME:PASSWORD@HOST:5432/vrm_predictive_db
```

URL-encode special characters in the password. Keep `.env` private.

## Manual setup

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# edit .env
python check_db.py
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8501
```

Open <http://127.0.0.1:8501> after Uvicorn starts.

The frontend is served by the backend; there is no separate `npm run` command. To run it directly from PowerShell:

```powershell
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8501
```

Then open <http://127.0.0.1:8501>. The `run_windows.bat` launcher runs this same command after installing the Python dependencies.

## Project structure

```text
backend/
  main.py       FastAPI routes and static-file server
  services.py   Database, CSV, aggregation, caching, and explorer services
frontend/
  index.html    Dashboard markup
  css/style.css Responsive enterprise styling
  js/app.js     Fetch calls, filters, charts, tables, and UI state
check_db.py     Read-only connection and schema test
dba_readonly_role.sql
run_windows.bat
```

`app.py` is the previous Streamlit implementation and is no longer the application entry point. Start the migrated application with `backend.main:app`.

## Dashboard features

- Database and CSV upload modes.
- Store selection, custom date range, and 7, 14, and 30 day shortcuts.
- Daily sales, quantity, total sales, and average-per-day KPIs.
- Overview trend with a seven-day average.
- Department rankings and previous-day movement.
- Sales comparison by store.
- OSA calculation using `actual_units / (actual_units + lost_units)` only when `evaluated_hours > 0`; unevaluated days display `no data`.
- Sales detail table with CSV download.
- Loading, error, empty, and refresh states without a full page reload.

## API endpoints

The frontend calls these same-origin routes:

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Health check |
| `GET /api/stores` | Store list |
| `GET /api/sales/latest` | Latest sales date |
| `GET /api/sales/summary` | KPIs, daily trend, departments, stores, and detail rows |
| `GET /api/sales/osa` | OSA daily results |
| `POST /api/upload-csv` | Validate and store a CSV upload token |
| `POST /api/refresh` | Clear backend caches |
| `GET /api/explorer/datasets` | Approved explorer datasets only |
| `GET /api/explorer/columns` | Columns for an approved dataset |
| `GET /api/explorer` | Filtered explorer rows and matching count |

Example summary request:

```text
/api/sales/summary?start=2026-11-24&end=2026-12-23&store_id=101
```

Use `store_id=-1` or omit the store parameter for all stores. CSV requests use the `upload_id` returned by `/api/upload-csv`.

## CSV format

The upload must contain these columns:

```text
Sales Date,Department,Products Sold (Unique),Total Qty Sold,Total Sales Amount
```

Sales dates must use `MM/DD/YYYY`. `sample_sales.csv` contains made-up data for testing and intentionally omits one day.

## Database and security

- PostgreSQL database: `vrm_predictive_db`.
- The backend reads `public.sales_transaction_events`, `vrm.dim_store`, `public.store_boh_inventory`, and `vrm.agg_store_sku_daily` for dashboard functions.
- Explorer access is restricted to the allowlist in `backend/services.py`; user/account tables are never exposed.
- Database sessions set `default_transaction_read_only=on` and a 60-second `statement_timeout`.
- The query executor rejects any statement that does not start with `SELECT`.
- All user filter values are bound parameters. Dates use direct `>= start` and `< end + 1 day` bounds.
- No database records, indexes, or ETL data are modified by this application.
- `dba_readonly_role.sql` contains a SELECT-only role template. It contains no password.

## Performance

Normal dashboard ranges (up to 31 days) use one indexed aggregate query per dataset. Longer reads fall back to seven-day windows, and repeated reads are cached in memory until the process restarts or `/api/refresh` is called. Ask a DBA to inspect these indexes before increasing the timeout:

```sql
CREATE INDEX ... ON public.sales_transaction_events (store_id, sales_date);
CREATE INDEX ... ON public.sales_transaction_events (sales_date);
```

The application never creates indexes automatically.

## Testing and troubleshooting

Run:

```powershell
python -m py_compile backend\services.py backend\main.py check_db.py
node --check frontend\js\app.js
python check_db.py
```

If `check_db.py` reports a connection error, verify the host, port, firewall, VPN, and database credentials in `.env`. If a dashboard query reaches the 60-second timeout, use a narrower date range and ask the DBA to inspect the query plan and date indexes.
