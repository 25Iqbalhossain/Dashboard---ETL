"""Read-only store sales dashboard and database explorer."""
import datetime as dt
import logging
import os
import time
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

# =============================================================================
# SETTINGS - database objects and columns are defined here
# =============================================================================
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
CACHE_SECONDS = 300
QUERY_TIMEOUT_MS = 60_000
DEFAULT_RANGE_DAYS = 23
LOW_DAY_RATIO = 0.6
CURRENCY = "BBD"
MAX_EXPLORER_ROWS = 10_000
# =============================================================================

load_dotenv(Path(__file__).with_name(".env"))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
LOGGER = logging.getLogger("store_dashboard")
ALL_STORES = -1
NAVY, NAVY_2 = "#14213D", "#1B2A47"
BLUE, BLUE_HOVER = "#2878D0", "#1F65B5"
PAGE_BG, CARD, TEXT, MUTED, BORDER = "#F5F7FB", "#FFFFFF", "#1E293B", "#64748B", "#E2E8F0"
GREEN, ORANGE, RED = "#16A34A", "#D97706", "#DC2626"
CSV_COLUMNS = ["Sales Date", "Department", "Products Sold (Unique)", "Total Qty Sold", "Total Sales Amount"]


def apply_theme():
    st.markdown(f"""
    <style>
      @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
      :root {{ --primary: {BLUE}; --text: {TEXT}; --muted: {MUTED}; --border: {BORDER}; }}
      html, body, [class*="css"] {{ font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color: {TEXT}; }}
      .stApp {{ background: {PAGE_BG}; }}
      .block-container {{ max-width: 1500px; padding: .85rem 2.25rem 3rem; }}

      /* Sidebar */
      section[data-testid="stSidebar"] {{ width: 270px !important; min-width: 270px !important; background: {NAVY}; border-right: 1px solid rgba(255,255,255,.08); }}
      section[data-testid="stSidebar"][aria-expanded="false"] {{ width: 0 !important; min-width: 0 !important; }}
      section[data-testid="stSidebar"] > div {{ padding: 1rem .9rem; }}
      section[data-testid="stSidebar"] h1, section[data-testid="stSidebar"] h2,
      section[data-testid="stSidebar"] h3, section[data-testid="stSidebar"] label,
      section[data-testid="stSidebar"] p {{ color: #F8FAFC !important; }}
      section[data-testid="stSidebar"] .stCaption {{ color: #CBD5E1 !important; }}
      section[data-testid="stSidebar"] [data-baseweb="select"] > div,
      section[data-testid="stSidebar"] [data-baseweb="input"],
      section[data-testid="stSidebar"] input {{ background: #FFFFFF !important; color: {TEXT} !important; border-color: #CBD5E1 !important; }}
      section[data-testid="stSidebar"] [data-baseweb="select"] svg {{ fill: {TEXT} !important; }}
      section[data-testid="stSidebar"] button {{ min-height: 2.35rem; background: {BLUE}; color: #FFFFFF !important; border: 1px solid {BLUE}; border-radius: 8px; font-weight: 600; }}
      section[data-testid="stSidebar"] button:hover {{ background: {BLUE_HOVER}; border-color: {BLUE_HOVER}; }}
      section[data-testid="stSidebar"] button:focus {{ box-shadow: 0 0 0 3px rgba(40,120,208,.35); }}
      section[data-testid="stSidebar"] .stButton > button {{ width: 100%; }}
      section[data-testid="stSidebar"] .stMarkdown {{ margin-bottom: .2rem; }}
      section[data-testid="stSidebar"] .stRadio [role="radiogroup"] {{ gap: .35rem; }}
      section[data-testid="stSidebar"] .stRadio label {{ color: #E2E8F0 !important; }}
      section[data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] {{ background: rgba(255,255,255,.08); border-color: #64748B; }}
      button[data-testid="stSidebarCollapseButton"], button[data-testid="stSidebarExpandButton"] {{ color: {NAVY}; z-index: 20; }}

      /* Header and cards */
      .workspace-nav-label {{ color: {MUTED}; font-size: .76rem; font-weight: 700; letter-spacing: .08em; margin: .1rem 0 .15rem; text-transform: uppercase; }}
      .workspace-nav {{ margin-bottom: .35rem; }}
      .dashboard-hero {{ background: linear-gradient(135deg, {NAVY} 0%, {NAVY_2} 48%, {BLUE} 100%); color: #FFFFFF; padding: 1rem 1.35rem; border-radius: 12px; margin: .1rem 0 .9rem; box-shadow: 0 8px 20px rgba(20,33,61,.13); }}
      .dashboard-hero h1 {{ margin: 0; color: #FFFFFF; font-size: 1.55rem; line-height: 1.2; font-weight: 700; letter-spacing: -.02em; }}
      .dashboard-hero p {{ margin: .3rem 0 0; color: #E2E8F0; font-size: .84rem; line-height: 1.35; }}
      div[data-testid="stMetric"] {{ background: {CARD}; border: 1px solid {BORDER}; border-top: 4px solid {BLUE}; border-radius: 12px; padding: 1rem 1.05rem .85rem; box-shadow: 0 3px 12px rgba(15,23,42,.06); min-height: 116px; }}
      div[data-testid="stMetric"] label {{ color: {MUTED} !important; font-size: .78rem; font-weight: 600; }}
      div[data-testid="stMetricValue"] {{ color: {TEXT} !important; font-size: 1.4rem; font-weight: 700; }}
      div[data-testid="stMetricDelta"] {{ font-weight: 600; }}
      div[data-testid="stMetricDelta"] svg {{ display: none; }}

      /* Main controls, tabs, tables and notifications */
      .stRadio label, .stSelectbox label, .stDateInput label, .stMultiSelect label, .stTextInput label {{ color: {TEXT} !important; font-weight: 600; }}
      [data-baseweb="select"] > div, [data-baseweb="input"] {{ border-color: {BORDER}; border-radius: 8px; background: {CARD}; }}
      .stTabs [data-baseweb="tab-list"] {{ gap: 1.5rem; border-bottom: 1px solid {BORDER}; }}
      .stTabs [data-baseweb="tab"] {{ color: {MUTED}; font-weight: 600; padding: .7rem .15rem; }}
      .stTabs [aria-selected="true"] {{ color: {BLUE} !important; border-bottom-color: {BLUE} !important; }}
      [data-testid="stDataFrame"] {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 12px; overflow: hidden; }}
      [data-testid="stAlert"] {{ border-radius: 10px; border: 1px solid {BORDER}; }}
      [data-testid="stSpinner"] {{ color: {BLUE}; }}
      .stDownloadButton button {{ background: {BLUE}; color: #FFFFFF; border: 1px solid {BLUE}; border-radius: 8px; font-weight: 600; }}
      .stDownloadButton button:hover {{ background: {BLUE_HOVER}; border-color: {BLUE_HOVER}; }}
      h1, h2, h3 {{ color: {TEXT}; letter-spacing: -.015em; }}
      h2 {{ font-size: 1.35rem; }} h3 {{ font-size: 1.05rem; }}
      @media (max-width: 900px) {{ .block-container {{ padding: .75rem 1rem 2.5rem; }} section[data-testid="stSidebar"] {{ width: 250px !important; min-width: 250px !important; }} .dashboard-hero h1 {{ font-size: 1.4rem; }} }}
      @media (max-width: 640px) {{ section[data-testid="stSidebar"] > div {{ padding: 1rem .75rem; }} .dashboard-hero {{ padding: 1.15rem; }} }}
    </style>
    """, unsafe_allow_html=True)


def plot_config():
    return {"displayModeBar": False, "responsive": True}


@st.cache_resource
def get_engine():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10,
        "options": f"-c default_transaction_read_only=on -c statement_timeout={QUERY_TIMEOUT_MS}"})


def run_query(sql, params=None):
    started = time.perf_counter()
    try:
        with get_engine().connect() as conn:
            result = pd.read_sql(text(sql), conn, params=params or {})
        LOGGER.info("query completed rows=%s seconds=%.2f", len(result), time.perf_counter() - started)
        return result
    except Exception:
        LOGGER.exception("query failed after %.2f seconds", time.perf_counter() - started)
        raise


def safe_table(table):
    # Table names come only from the fixed allowlist above / the catalog intersection.
    if table not in EXPLORER_TABLES.values() or table.lower() in EXCLUDED_TABLES:
        raise ValueError("Table is not available for exploration.")
    schema, name = table.split(".", 1)
    return f'"{schema}"."{name}"'


@st.cache_data(ttl=3600, show_spinner=False)
def list_available_tables():
    df = run_query("SELECT schemaname, tablename FROM pg_catalog.pg_tables WHERE schemaname IN ('public','vrm')", {})
    present = {f"{r.schemaname}.{r.tablename}" for r in df.itertuples()}
    return [(label, table) for label, table in EXPLORER_TABLES.items()
            if table in present and table.lower() not in EXCLUDED_TABLES]


@st.cache_data(ttl=3600, show_spinner=False)
def table_columns(table):
    schema, name = table.split(".", 1)
    return run_query("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema=:schema AND table_name=:name ORDER BY ordinal_position",
                     {"schema": schema, "name": name})


@st.cache_data(ttl=3600, show_spinner=False)
def load_stores():
    return run_query(f"SELECT store_id, store_name FROM {safe_table(STORE_TABLE)} ORDER BY store_id")


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def load_latest_date(store_id):
    filt = " AND store_id=:store_id" if store_id is not None else ""
    df = run_query(f"SELECT MAX(sales_date) d FROM {safe_table(SALES_TABLE)} WHERE TRUE{filt}", {"store_id": store_id})
    v = df.d.iloc[0]
    return None if pd.isna(v) else pd.Timestamp(v).date()


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def _load_sales_chunk(store_id, start, end):
    filt = " AND store_id=:store_id" if store_id is not None else ""
    df = run_query(f"""SELECT CAST(sales_date AS date) sale_date,
        COALESCE(category_name,'UNKNOWN') department, COUNT(DISTINCT sku) products,
        COALESCE(SUM(total_qty_sold),0) qty, COALESCE(SUM(total_revenue),0) amount
        FROM {safe_table(SALES_TABLE)} WHERE sales_date>=:start AND sales_date<:end_excl{filt}
        GROUP BY 1,2""",
        {"start": start, "end_excl": end + dt.timedelta(days=1), "store_id": store_id})
    df["sale_date"] = pd.to_datetime(df.sale_date).dt.date
    for c in ("products", "qty", "amount"):
        df[c] = pd.to_numeric(df[c]).astype(float)
    return df


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Aggregating sales...")
def load_sales(store_id, start, end):
    """Load sales in small date chunks for all-store requests.

    A single all-store aggregation can exceed PostgreSQL's timeout on large
    event tables even when the requested range is only a month. Chunking keeps
    each indexed date scan bounded and produces the same result after concat.
    """
    if store_id is not None or (end - start).days <= 7:
        return _load_sales_chunk(store_id, start, end).sort_values(["sale_date", "amount"], ascending=[True, False])
    pieces = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + dt.timedelta(days=6))
        pieces.append(_load_sales_chunk(None, cursor, chunk_end))
        cursor = chunk_end + dt.timedelta(days=1)
    if not pieces:
        return pd.DataFrame(columns=["sale_date", "department", "products", "qty", "amount"])
    return pd.concat(pieces, ignore_index=True).sort_values(["sale_date", "amount"], ascending=[True, False])


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def load_store_counts(start, end):
    pieces = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + dt.timedelta(days=6))
        pieces.append(run_query(
            f"SELECT CAST(sales_date AS date) d, COUNT(DISTINCT store_id) n "
            f"FROM {safe_table(SALES_TABLE)} WHERE sales_date>=:start AND sales_date<:end_excl GROUP BY 1",
            {"start": cursor, "end_excl": chunk_end + dt.timedelta(days=1)}))
        cursor = chunk_end + dt.timedelta(days=1)
    df = pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame(columns=["d", "n"])
    return {pd.Timestamp(d).date(): int(n) for d, n in zip(df.d, df.n)}


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def load_store_totals(start, end):
    """Sales totals by store, queried in bounded windows for the comparison tab."""
    pieces = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + dt.timedelta(days=6))
        pieces.append(run_query(
            f"SELECT store_id, MAX(store_name) AS store_name, "
            f"SUM(total_revenue) AS amount, SUM(total_qty_sold) AS qty "
            f"FROM {safe_table(SALES_TABLE)} WHERE sales_date>=:start AND sales_date<:end_excl "
            f"GROUP BY store_id ORDER BY amount DESC",
            {"start": cursor, "end_excl": chunk_end + dt.timedelta(days=1)}))
        cursor = chunk_end + dt.timedelta(days=1)
    if not pieces:
        return pd.DataFrame(columns=["store_id", "store_name", "amount", "qty"])
    out = pd.concat(pieces, ignore_index=True)
    return out.groupby(["store_id", "store_name"], as_index=False)[["amount", "qty"]].sum().sort_values("amount", ascending=False)


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def _load_osa_chunk(store_id, start, end):
    filt = " AND store_id=:store_id" if store_id is not None else ""
    return run_query(f"""SELECT sales_date::date AS osa_date,
        SUM(actual_units) AS actual_units, SUM(expected_units) AS expected_units,
        SUM(lost_units) AS lost_units, SUM(evaluated_hours) AS evaluated_hours
        FROM {safe_table(OSA_TABLE)} WHERE sales_date>=:start AND sales_date<:end_excl{filt}
        GROUP BY sales_date::date ORDER BY osa_date""",
        {"start": start, "end_excl": end + dt.timedelta(days=1), "store_id": store_id})


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def load_osa(store_id, start, end):
    """Aggregate OSA in bounded date windows to avoid a large-table timeout."""
    pieces = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + dt.timedelta(days=6))
        pieces.append(_load_osa_chunk(store_id, cursor, chunk_end))
        cursor = chunk_end + dt.timedelta(days=1)
    if not pieces:
        return pd.DataFrame(columns=["osa_date", "actual_units", "expected_units", "lost_units", "evaluated_hours"])
    return pd.concat(pieces, ignore_index=True).sort_values("osa_date")


def parse_csv(file):
    raw = pd.read_csv(file, dtype=str, encoding="utf-8-sig")
    raw.columns = [c.strip() for c in raw.columns]
    missing = [c for c in CSV_COLUMNS if c not in raw.columns]
    if missing:
        raise ValueError("Missing columns: " + ", ".join(missing))
    out = pd.DataFrame({"sale_date": pd.to_datetime(raw[CSV_COLUMNS[0]].str.strip(), format="%m/%d/%Y", errors="coerce"),
                        "department": raw[CSV_COLUMNS[1]].fillna("UNKNOWN").str.strip()})
    for col, src in zip(("products", "qty", "amount"), CSV_COLUMNS[2:]):
        out[col] = pd.to_numeric(raw[src].str.replace(",", "", regex=False), errors="coerce")
    if out.isna().any(axis=None):
        raise ValueError("CSV contains invalid dates or numeric values.")
    out["sale_date"] = out.sale_date.dt.date
    return out.groupby(["sale_date", "department"], as_index=False)[["products", "qty", "amount"]].sum()


def daily_totals(df, start, end):
    dates = [d.date() for d in pd.date_range(start, end)]
    return df.groupby("sale_date")[["qty", "amount"]].sum().reindex(dates)


def dashboard_view():
    st.sidebar.markdown("### Data source")
    source = st.sidebar.radio("Sales data", ["Database", "CSV upload"], horizontal=True, label_visibility="collapsed")
    sid = None
    if source == "CSV upload":
        file = st.sidebar.file_uploader("CSV file", type="csv")
        if file is None:
            st.info("Upload a CSV with: " + ", ".join(CSV_COLUMNS)); return
        try: data = parse_csv(file)
        except Exception as exc: st.error(f"Could not read CSV: {exc}"); return
        if data.empty: st.warning("No data rows found."); return
        latest = data.sale_date.max(); start0 = max(data.sale_date.min(), latest-dt.timedelta(days=29)); label = f"CSV · {file.name}"
    else:
        try:
            stores_df = load_stores()
            names = {int(x.store_id): f"{int(x.store_id)} · {x.store_name}" for x in stores_df.itertuples()}
            st.sidebar.markdown("### Filters")
            # Start with one store so the first render uses the selective
            # (store_id, sales_date) path. All stores remains available.
            store_options = list(names) + [ALL_STORES]
            choice = st.sidebar.selectbox("Store", store_options, index=0, format_func=lambda x: "All stores" if x == ALL_STORES else names[x])
            sid = None if choice == ALL_STORES else choice
            latest = load_latest_date(sid)
            if latest is None: st.warning("No sales found for this selection."); return
            start0 = latest-dt.timedelta(days=29); data = None; label = "All stores" if sid is None else names[sid]
        except (RuntimeError, SQLAlchemyError, pd.errors.DatabaseError, ValueError) as exc:
            st.error(f"Database problem: {getattr(exc, 'orig', exc)}"); st.info("Check the database connection and sales indexes."); return
    quick = st.sidebar.columns(3)
    for col, days in zip(quick, (7, 14, 30)):
        if col.button(f"{days} days", use_container_width=True):
            st.session_state["date_range"] = (max(start0, latest-dt.timedelta(days=days-1)), latest)
    range_days = st.session_state.get("range_days", 30)
    start_default = max(start0, latest-dt.timedelta(days=range_days-1))
    picked = st.sidebar.date_input("Date range", value=(start_default, latest), key="date_range")
    if not isinstance(picked, (list, tuple)) or len(picked) != 2: st.info("Select a start and end date."); return
    start, end = picked
    if start > end: st.error("Start date must be on or before end date."); return
    if source == "Database":
        try: data = load_sales(sid, start-dt.timedelta(days=7), end); counts = load_store_counts(start, end) if sid is None else {}
        except (RuntimeError, SQLAlchemyError, pd.errors.DatabaseError) as exc:
            msg = str(getattr(exc, "orig", exc)); st.error("The sales query timed out or failed."); st.info(msg if "timeout" not in msg.lower() else "Try a shorter range, or ask the DBA to verify indexes on sales_date and (store_id, sales_date)."); return
    else: counts = {}
    day_df = data[(data.sale_date >= start) & (data.sale_date <= end)]
    if day_df.empty: st.warning("No sales in this date range."); return
    daily = daily_totals(data, start-dt.timedelta(days=7), end); day = day_df.sale_date.max(); prev, week = day-dt.timedelta(days=1), day-dt.timedelta(days=7)
    st.markdown(f'<div class="dashboard-hero"><h1>Store performance</h1><p>{label} &nbsp;·&nbsp; {start:%d %b %Y} — {end:%d %b %Y} &nbsp;·&nbsp; Last data {latest:%d %b %Y}</p></div>', unsafe_allow_html=True)
    missing = [d for d in daily.index if start <= d <= end and pd.isna(daily.at[d, "amount"])]
    if missing: st.warning("Missing days: " + ", ".join(d.strftime("%d %b") for d in missing))
    vals = daily.loc[[d for d in daily.index if start <= d <= end], "amount"].dropna()
    if len(vals) and (vals < vals.median()*LOW_DAY_RATIO).any(): st.warning("One or more days are unusually low compared with the median.")
    if counts and any(n < max(counts.values()) for n in counts.values()): st.warning("Some stores have no sales on one or more days.")
    def pct(field, other):
        if other not in daily.index or pd.isna(daily.at[other, field]) or daily.at[other, field] == 0: return None
        return (daily.at[day, field]-daily.at[other, field])/abs(daily.at[other, field])*100
    total_sales = float(day_df.amount.sum()); avg_sales = total_sales/max(1, (end-start).days+1)
    cards = st.columns(4)
    cards[0].metric("Daily sales", f"{daily.at[day,'amount']:,.2f} {CURRENCY}", None if pct('amount', prev) is None else f"{pct('amount', prev):+.1f}%")
    cards[1].metric("Quantity sold", f"{daily.at[day,'qty']:,.0f}", None if pct('qty', prev) is None else f"{pct('qty', prev):+.1f}%")
    cards[2].metric("Total sales", f"{total_sales:,.2f} {CURRENCY}", "Selected range")
    cards[3].metric("Average per day", f"{avg_sales:,.2f} {CURRENCY}", "Calendar day")
    st.caption(f"Daily sales change: {pct('amount', prev) is not None and f'{pct("amount", prev):+.1f}% vs previous day' or 'no data'} · {pct('amount', week) is not None and f'{pct("amount", week):+.1f}% vs same day last week' or 'no data'}")
    overview, departments, stores_tab, osa_tab, detail_tab = st.tabs(["Overview", "Departments", "Stores", "OSA", "Detail"])
    with overview:
        avg = daily.amount.rolling(7,min_periods=5).mean(); fig = go.Figure(); fig.add_bar(x=daily.index,y=daily.amount,name="Daily sales",marker_color=BLUE); fig.add_scatter(x=daily.index,y=avg,name="7-day average",line={"color":ORANGE,"width":3},fill="tozeroy",fillcolor="rgba(235,104,52,.08)"); fig.update_layout(height=370,margin=dict(l=10,r=10,t=20,b=10),plot_bgcolor="white",paper_bgcolor="white",hovermode="x unified"); st.plotly_chart(fig,use_container_width=True,config=plot_config())
    with departments:
        left,right=st.columns(2); top=day_df.groupby("department").amount.sum().nlargest(15).sort_values()
        left.subheader("Top 15 departments"); f=go.Figure(go.Bar(x=top.values,y=top.index,orientation="h",marker_color=BLUE)); f.update_layout(height=480,margin=dict(l=10,r=10,t=10,b=10),plot_bgcolor="white",paper_bgcolor="white"); left.plotly_chart(f,use_container_width=True,config=plot_config())
        p=day_df[day_df.sale_date.isin([prev,day])].pivot_table(index="department",columns="sale_date",values="amount",aggfunc="sum").reindex(columns=[prev,day]).fillna(0); p["change"]=p[day]-p[prev]; movers=pd.concat([p.nsmallest(8,"change"),p.nlargest(8,"change")]).sort_values("change"); right.subheader("Biggest changes vs previous day"); f=go.Figure(go.Bar(x=movers.change,y=movers.index,orientation="h",marker_color=[RED if x<0 else GREEN for x in movers.change])); f.update_layout(height=480,margin=dict(l=10,r=10,t=10,b=10),plot_bgcolor="white",paper_bgcolor="white"); right.plotly_chart(f,use_container_width=True,config=plot_config())
    with stores_tab:
        if source == "CSV upload": st.info("Store comparison is available for database data.")
        else:
            try:
                st_df=load_store_totals(start,end).head(20); st_df["label"]=st_df.store_id.astype(str)+" · "+st_df.store_name.fillna(""); f=go.Figure(go.Bar(x=st_df.amount,y=st_df.label,orientation="h",marker_color=BLUE)); f.update_layout(height=520,margin=dict(l=10,r=10,t=10,b=10),plot_bgcolor="white",paper_bgcolor="white"); st.plotly_chart(f,use_container_width=True,config=plot_config())
            except (SQLAlchemyError,pd.errors.DatabaseError) as exc: st.error(f"Store comparison unavailable: {getattr(exc,'orig',exc)}")
    with osa_tab:
        if source == "CSV upload": st.info("OSA is available for database data only.")
        else:
            try:
                osa=load_osa(sid,start,end)
                if osa.empty: st.info("OSA: no data")
                else:
                    osa["osa_pct"]=osa.apply(lambda r: 100*r.actual_units/(r.actual_units+r.lost_units) if r.evaluated_hours>0 and r.actual_units+r.lost_units>0 else None,axis=1)
                    calendar = pd.DataFrame({"osa_date": [d.date() for d in pd.date_range(start, end)]})
                    osa = calendar.merge(osa, on="osa_date", how="left")
                    shown=osa[["osa_date","osa_pct","evaluated_hours"]].rename(columns={"osa_date":"Date","osa_pct":"OSA %","evaluated_hours":"Evaluated hours"})
                    shown["OSA %"] = shown["OSA %"].map(lambda x: "no data" if pd.isna(x) else f"{x:.1f}%")
                    st.dataframe(shown,hide_index=True,use_container_width=True)
                    f=go.Figure(go.Scatter(x=osa.osa_date,y=osa.osa_pct,mode="lines+markers",line={"color":GREEN,"width":3},connectgaps=False)); f.update_yaxes(range=[0,100],ticksuffix="%"); f.update_layout(height=300,margin=dict(l=10,r=10,t=10,b=10),plot_bgcolor="white",paper_bgcolor="white"); st.plotly_chart(f,use_container_width=True,config=plot_config())
            except (SQLAlchemyError,pd.errors.DatabaseError) as exc: st.warning(f"OSA unavailable: {getattr(exc,'orig',exc)}")
    with detail_tab:
        detail=day_df.sort_values(["sale_date","amount"],ascending=[True,False]).rename(columns={"sale_date":CSV_COLUMNS[0],"department":CSV_COLUMNS[1],"products":CSV_COLUMNS[2],"qty":CSV_COLUMNS[3],"amount":CSV_COLUMNS[4]}); st.dataframe(detail,hide_index=True,use_container_width=True); st.download_button("Download CSV",detail.to_csv(index=False).encode("utf-8-sig"),"sales_detail.csv","text/csv")


def explorer_view():
    try:
        tables = list_available_tables()
        if not tables: st.warning("None of the configured explorer tables exist or are visible to this database user."); return
        label = st.selectbox("Data set", [x[0] for x in tables])
        table = dict(tables)[label]
        cols_df = table_columns(table)
        available = cols_df.column_name.tolist()
        date_candidates = [c for c in available if c in ("sales_date","inventory_date","date","created_at","updated_at")]
        with st.expander("Filters", expanded=True):
            date_col = st.selectbox("Date column", ["(none)"]+date_candidates)
            dates = st.date_input("Date range", value=(dt.date.today()-dt.timedelta(days=30),dt.date.today()), disabled=date_col=="(none)")
            store_col = "store_id" if "store_id" in available else None
            store_values = []
            if store_col:
                # The dimension table is small; DISTINCT on an event table can scan millions of rows.
                store_values = load_stores().store_id.dropna().tolist()
            selected_stores = st.multiselect("Stores",store_values,default=[]) if store_col else []
            category_col = next((c for c in ("category_name","category","department") if c in available),None)
            category = st.text_input("Category contains") if category_col else ""
            brand = st.text_input("Brand contains") if "brand" in available else ""
            search = st.text_input("Search text (SKU/product/name)")
        selected_cols=st.multiselect("Columns",available,default=available[:min(8,len(available))])
        max_rows=st.slider("Maximum rows",100,MAX_EXPLORER_ROWS,1000,100)
        where=[]; params={}
        if date_col!="(none)" and isinstance(dates,(list,tuple)) and len(dates)==2:
            where += [f'"{date_col}" >= :dstart',f'"{date_col}" < :dend'];params.update(dstart=dates[0],dend=dates[1]+dt.timedelta(days=1))
        if selected_stores: where.append('"store_id" = ANY(:stores)');params["stores"]=selected_stores
        if category: where.append(f'"{category_col}" ILIKE :category');params["category"]="%"+category+"%"
        if brand: where.append('"brand" ILIKE :brand');params["brand"]="%"+brand+"%"
        if search:
            search_cols=[c for c in available if c.lower() in ("sku","product_name","store_name","brand")]
            if search_cols: where.append("("+" OR ".join(f'CAST("{c}" AS text) ILIKE :search' for c in search_cols)+")");params["search"]="%"+search+"%"
        clause=" WHERE "+" AND ".join(where) if where else ""
        table_sql=safe_table(table)
        count=run_query(f"SELECT COUNT(*) n FROM {table_sql}{clause}",params).n.iloc[0]
        st.write(f"Matching rows: **{count:,}** (showing up to {max_rows:,})")
        projection=", ".join(f'"{c}"' for c in selected_cols) or "*"
        order=f' ORDER BY "{date_col}" DESC' if date_col!="(none)" else ""
        result=run_query(f"SELECT {projection} FROM {table_sql}{clause}{order} LIMIT :limit",{**params,"limit":max_rows})
        st.dataframe(result,hide_index=True,use_container_width=True)
        st.download_button("Download matching rows as CSV",result.to_csv(index=False).encode("utf-8-sig"),"explorer.csv","text/csv")
    except (RuntimeError,SQLAlchemyError,pd.errors.DatabaseError,ValueError) as exc:
        message = str(getattr(exc, 'orig', exc))
        if "statement timeout" in message.lower() or "querycanceled" in message.lower():
            st.error("Explorer query exceeded PostgreSQL's statement timeout.")
            st.info("Try a narrower date range or fewer filters. For persistently slow queries, ask your DBA to inspect the relevant indexes and query plan.")
        else:
            st.error(f"Explorer query failed: {message}")


def main():
    st.set_page_config(page_title="Store sales", layout="wide", initial_sidebar_state="expanded")
    apply_theme()
    st.markdown('<div class="workspace-nav-label">Workspace</div>', unsafe_allow_html=True)
    view=st.radio("View", ["Sales dashboard", "Data explorer"], horizontal=True,
                  label_visibility="collapsed")
    if st.sidebar.button("Refresh data", type="primary"):
        st.cache_data.clear()
        st.rerun()
    if view=="Sales dashboard": dashboard_view()
    else: explorer_view()


if __name__ == "__main__": main()
