import { applyTheme, initTheme } from "/frontend/js/theme.js";

const state = {
  source: "database",
  uploadId: null,
  latest: null,
  summary: null,
  osa: [],
  charts: {},
  activeView: "dashboard",
  // Detail table client-side state
  detailFilter: "",
  detailSortCol: "sale_date",
  detailSortDir: "desc",
  detailPage: 1,
  detailPageSize: 25,
  // Explorer server-side pagination state
  explorerColumns: [],
  explorerRows: [],
  explorerTotal: 0,
  explorerPage: 1,
  explorerPageSize: 50,
  // Pipeline checkpoint state
  pipelineRows: [],
  pipelineTotal: 0,
  pipelineFilter: "",
  pipelinePage: 1,
  pipelinePageSize: 25,
  pipelineLoaded: false,
  // Auth state
  auth: {
    authenticated: false,
    user: null,
    session: null,
    csrfToken: null,
  },
};

const $ = (id) => document.getElementById(id);

const money = (value) =>
  `${Number(value ?? 0).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })} BBD`;

const integer = (value) =>
  Number(value ?? 0).toLocaleString(undefined, { maximumFractionDigits: 0 });

const iso = (date) => date.toISOString().slice(0, 10);
const dateObject = (value) => new Date(`${value}T00:00:00`);

const escapeHtml = (value) =>
  String(value ?? "").replace(/[&<>'"]/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "'": "&#39;",
    '"': "&quot;",
  }[character]));

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function formatDateTime(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatBytes(bytes) {
  const num = Number(bytes ?? 0);
  if (num < 1024) return `${num} B`;
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
  return `${(num / (1024 * 1024)).toFixed(2)} MB`;
}

function formatUptime(seconds) {
  const s = Math.max(0, Number(seconds ?? 0));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h ${m}m`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m ${s % 60}s`;
}

// ---------------------------------------------------------------------------
// API helper with CSRF support
// ---------------------------------------------------------------------------

async function api(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers || {});
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && state.auth.csrfToken) {
    headers.set("X-CSRF-Token", state.auth.csrfToken);
  }
  const response = await fetch(url, {
    credentials: "same-origin",
    ...options,
    headers,
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.detail || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return body;
}

// ---------------------------------------------------------------------------
// UI Feedback helpers
// ---------------------------------------------------------------------------

let toastTimer = null;
function toast(message, type = "info") {
  const node = $("toast");
  node.textContent = message;
  node.className = "toast";
  if (type === true || type === "error") node.classList.add("error");
  if (type === "success") node.classList.add("success");
  node.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.add("hidden"), 3800);
}

let loadingCount = 0;
function setLoading(isLoading, text = "Loading dashboard data…") {
  loadingCount = Math.max(0, loadingCount + (isLoading ? 1 : -1));
  const active = loadingCount > 0;
  $("top-progress").classList.toggle("hidden", !active);
  $("loading").classList.toggle("hidden", !active);
  if (isLoading) $("loading-text").textContent = text;
}

function setStatus(message) {
  $("sidebar-status").textContent = message;
  $("last-updated").textContent = message;
}

function setFormFeedback(id, message, type = "success") {
  const node = $(id);
  if (!node) return;
  if (!message) {
    node.classList.add("hidden");
    node.textContent = "";
    return;
  }
  node.textContent = message;
  node.className = `form-feedback ${type}`;
}

function renderAlerts(messages = [], type = "") {
  const container = $("alerts");
  if (!messages.length) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML = messages
    .map((message) => `<div class="alert ${escapeHtml(type)}">${escapeHtml(message)}</div>`)
    .join("");
}

// ---------------------------------------------------------------------------
// Status badge & table cell formatting
// ---------------------------------------------------------------------------

const STATUS_COL_NAMES = new Set([
  "status", "state", "sync_status", "run_status",
  "job_status", "pipeline_status", "etl_status", "last_status",
]);

function getStatusVariant(raw) {
  const normalized = String(raw ?? "").trim().toUpperCase();
  if (!normalized) return "status-neutral";
  if (["COMPLETED", "COMPLETE", "SUCCESS", "SUCCEEDED", "OK", "DONE", "HEALTHY", "ACTIVE", "TRUE"].includes(normalized)) {
    return "status-completed";
  }
  if (["FAILED", "FAILURE", "ERROR", "ABORTED", "TIMEOUT", "UNAVAILABLE"].includes(normalized)) {
    return "status-failed";
  }
  if (["NO_NEW_DATA", "NO DATA", "EMPTY", "NONE_NEW", "UNCHANGED"].includes(normalized)) {
    return "status-no-new-data";
  }
  if (["RUNNING", "IN_PROGRESS", "PROCESSING", "STARTED", "SYNCING"].includes(normalized)) {
    return "status-running";
  }
  if (["PENDING", "QUEUED", "WAITING", "RETRYING", "PARTIAL", "WARNING", "DEGRADED"].includes(normalized)) {
    return "status-warning";
  }
  return "status-neutral";
}

function renderBadgeLabel(label, variant = "status-neutral") {
  return `<span class="status-badge ${variant}"><span class="status-dot" aria-hidden="true"></span>${escapeHtml(label)}</span>`;
}

function renderStatusBadge(value) {
  const label = String(value ?? "").trim().toUpperCase() || "UNKNOWN";
  return renderBadgeLabel(label, getStatusVariant(label));
}

function isNumericColumn(col, sampleValues = []) {
  const lower = col.toLowerCase();
  if (/(amount|revenue|sales|price|cost|qty|quantity|units|products|count|hours|pct|percent|change|total|avg|average|latency|size)/.test(lower)) {
    return true;
  }
  const nonNull = sampleValues.filter((v) => v !== null && v !== undefined && v !== "");
  if (!nonNull.length) return false;
  return nonNull.every((v) => typeof v === "number" && Number.isFinite(v));
}

function isDateColumn(col) {
  return /(date|_at$|timestamp)/.test(col.toLowerCase());
}

function formatCellValue(col, value, isNumCol) {
  if (value === null || value === undefined) {
    return `<span class="cell-null" title="NULL value">NULL</span>`;
  }
  if (typeof value === "string" && value.trim() === "") {
    return `<span class="cell-empty" title="Empty value">—</span>`;
  }
  if (typeof value === "boolean") {
    return renderStatusBadge(value ? "YES" : "NO");
  }
  if (STATUS_COL_NAMES.has(col.toLowerCase())) {
    return renderStatusBadge(value);
  }
  if (typeof value === "number" || (isNumCol && value !== "" && !Number.isNaN(Number(value)))) {
    const num = Number(value);
    if (Number.isFinite(num)) {
      const lower = col.toLowerCase();
      if (/(pct|percent)/.test(lower)) {
        return `<span class="${num === 0 ? "cell-zero" : ""}">${num.toFixed(1)}%</span>`;
      }
      if (/(amount|revenue|price|cost|sales|total_sales|discount)/.test(lower) && !/qty|count|products/.test(lower)) {
        return `<span class="${num === 0 ? "cell-zero" : ""}">${num.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>`;
      }
      if (Number.isInteger(num)) {
        return `<span class="${num === 0 ? "cell-zero" : ""}">${num.toLocaleString()}</span>`;
      }
      return `<span class="${num === 0 ? "cell-zero" : ""}">${num.toLocaleString(undefined, { maximumFractionDigits: 2 })}</span>`;
    }
  }
  const str = String(value);
  if (isDateColumn(col) && /^\d{4}-\d{2}-\d{2}T/.test(str)) {
    return escapeHtml(formatDateTime(str));
  }
  return escapeHtml(str);
}

function buildTableHtml(rows, { sortCol = null, sortDir = "asc", sortable = false, emptyTitle = "No matching rows", emptyText = "Try adjusting your filters or date range." } = {}) {
  if (!rows || !rows.length) {
    return `
      <div class="empty-state">
        <strong>${escapeHtml(emptyTitle)}</strong>
        <p>${escapeHtml(emptyText)}</p>
      </div>
    `;
  }

  const columns = Object.keys(rows[0]);
  const numericCols = new Set(
    columns.filter((col) => isNumericColumn(col, rows.slice(0, 20).map((r) => r[col])))
  );

  const headers = columns.map((column) => {
    const label = column.replaceAll("_", " ");
    const classes = [];
    if (numericCols.has(column)) classes.push("col-num");
    if (sortable) classes.push("sortable");
    let indicator = "";
    if (sortable) {
      if (sortCol === column) {
        classes.push(sortDir === "asc" ? "sort-asc" : "sort-desc");
        indicator = `<span class="sort-indicator" aria-hidden="true">${sortDir === "asc" ? "▲" : "▼"}</span>`;
      } else {
        indicator = `<span class="sort-indicator" aria-hidden="true">↕</span>`;
      }
    }
    const dataAttr = sortable ? `data-sort-col="${escapeHtml(column)}"` : "";
    return `<th class="${classes.join(" ")}" ${dataAttr}>${escapeHtml(label)}${indicator}</th>`;
  }).join("");

  const body = rows.map((row) => {
    const cells = columns.map((column) => {
      const value = row[column];
      const isNum = numericCols.has(column);
      const classes = [];
      if (isNum) classes.push("col-num");
      else if (isDateColumn(column)) classes.push("col-date");
      const rawStr = value === null || value === undefined ? "" : String(value);
      const shouldTruncate = rawStr.length > 48 && !STATUS_COL_NAMES.has(column.toLowerCase());
      if (shouldTruncate) classes.push("col-truncate");
      const titleAttr = shouldTruncate ? `title="${escapeHtml(rawStr)}"` : "";
      return `<td class="${classes.join(" ")}" ${titleAttr}>${formatCellValue(column, value, isNum)}</td>`;
    }).join("");
    return `<tr>${cells}</tr>`;
  }).join("");

  return `<table class="data-table"><thead><tr>${headers}</tr></thead><tbody>${body}</tbody></table>`;
}

function renderPagination(container, { total, page, pageSize, onPage }) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  if (total === 0) {
    container.classList.add("hidden");
    container.innerHTML = "";
    return;
  }
  const safePage = Math.max(1, Math.min(page, totalPages));
  const startIdx = (safePage - 1) * pageSize + 1;
  const endIdx = Math.min(total, safePage * pageSize);

  container.classList.remove("hidden");
  container.innerHTML = `
    <span class="pagination-info">Showing ${startIdx.toLocaleString()}–${endIdx.toLocaleString()} of ${total.toLocaleString()} row(s)</span>
    <div class="pagination-controls">
      <button class="page-btn" type="button" data-page="1" ${safePage <= 1 ? "disabled" : ""} aria-label="First page">«</button>
      <button class="page-btn" type="button" data-page="${safePage - 1}" ${safePage <= 1 ? "disabled" : ""}>Prev</button>
      <span class="pagination-info" style="padding:0 6px">Page ${safePage} / ${totalPages}</span>
      <button class="page-btn" type="button" data-page="${safePage + 1}" ${safePage >= totalPages ? "disabled" : ""}>Next</button>
      <button class="page-btn" type="button" data-page="${totalPages}" ${safePage >= totalPages ? "disabled" : ""} aria-label="Last page">»</button>
    </div>
  `;

  container.querySelectorAll("[data-page]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = Number(btn.dataset.page);
      if (target >= 1 && target <= totalPages && target !== safePage) {
        onPage(target);
      }
    });
  });
}

// ---------------------------------------------------------------------------
// CSV export
// ---------------------------------------------------------------------------

function buildCsv(rows) {
  const columns = Object.keys(rows[0]);
  const csvRows = rows.map((row) =>
    columns.map((column) => `"${String(row[column] ?? "").replaceAll('"', '""')}"`).join(",")
  );
  return [columns.join(","), ...csvRows].join("\n");
}

function csvDownload(rows, filename, button = null) {
  if (!rows || !rows.length) {
    toast("No rows available to download.", "error");
    return;
  }
  const label = button?.querySelector(".button-label");
  const originalLabel = label?.textContent;
  const objectUrl = URL.createObjectURL(
    new Blob(["\ufeff" + buildCsv(rows)], { type: "text/csv;charset=utf-8;" })
  );

  if (button) {
    button.disabled = true;
    button.classList.add("is-loading");
    button.setAttribute("aria-busy", "true");
    if (label) label.textContent = "Preparing…";
  }

  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();

  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
    if (!button) return;
    button.disabled = false;
    button.classList.remove("is-loading");
    button.removeAttribute("aria-busy");
    if (label) label.textContent = originalLabel;
  }, 260);
}

// ---------------------------------------------------------------------------
// Charts (theme-aware using CSS variables)
// ---------------------------------------------------------------------------

function createChart(id, config) {
  const canvas = $(id);
  if (!canvas || typeof Chart === "undefined") return;
  if (state.charts[id]) state.charts[id].destroy();
  state.charts[id] = new Chart(canvas, config);
}

function commonChartOptions() {
  const tickColor = cssVar("--chart-tick") || "#64748B";
  const gridColor = cssVar("--chart-grid") || "#E2E8F0";
  return {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { labels: { color: tickColor, usePointStyle: true, padding: 14 } },
      tooltip: { mode: "index", intersect: false },
    },
    scales: {
      x: { grid: { display: false }, ticks: { color: tickColor } },
      y: { grid: { color: gridColor }, ticks: { color: tickColor } },
    },
  };
}

function renderTrend(rows = []) {
  const labels = rows.map((row) => row.sale_date);
  const values = rows.map((row) => (row.amount == null ? null : Number(row.amount)));
  const average = values.map((_, index) => {
    const window = values
      .slice(Math.max(0, index - 6), index + 1)
      .filter((value) => value != null);
    return window.length >= 5
      ? window.reduce((total, value) => total + value, 0) / window.length
      : null;
  });

  createChart("trend-chart", {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          label: "Daily sales",
          data: values,
          backgroundColor: cssVar("--chart-bar"),
          borderRadius: 5,
          order: 2,
        },
        {
          type: "line",
          label: "7-day average",
          data: average,
          borderColor: cssVar("--chart-avg"),
          backgroundColor: cssVar("--chart-avg-fill"),
          fill: true,
          tension: 0.35,
          pointRadius: 2,
          order: 1,
        },
      ],
    },
    options: commonChartOptions(),
  });
}

function renderDepartments(rows = []) {
  const topDepartments = [...rows]
    .sort((a, b) => Number(b.amount) - Number(a.amount))
    .slice(0, 15)
    .reverse();
  const weakestMovers = [...rows]
    .sort((a, b) => Number(a.change) - Number(b.change))
    .slice(0, 8);
  const strongestMovers = [...rows]
    .sort((a, b) => Number(b.change) - Number(a.change))
    .slice(0, 8);
  const movers = weakestMovers.concat(strongestMovers);
  const baseOptions = commonChartOptions();
  const barOptions = {
    ...baseOptions,
    indexAxis: "y",
    plugins: { ...baseOptions.plugins, legend: { display: false } },
  };

  createChart("department-chart", {
    type: "bar",
    data: {
      labels: topDepartments.map((row) => row.department),
      datasets: [{
        label: "Sales",
        data: topDepartments.map((row) => row.amount),
        backgroundColor: cssVar("--chart-bar"),
        borderRadius: 5,
      }],
    },
    options: barOptions,
  });

  const negColor = cssVar("--chart-neg");
  const posColor = cssVar("--chart-pos");
  createChart("movers-chart", {
    type: "bar",
    data: {
      labels: movers.map((row) => row.department),
      datasets: [{
        label: "Change",
        data: movers.map((row) => row.change),
        backgroundColor: movers.map((row) => (Number(row.change) < 0 ? negColor : posColor)),
        borderRadius: 5,
      }],
    },
    options: barOptions,
  });
}

function renderStores(rows = []) {
  const values = rows.slice(0, 20).reverse();
  const baseOptions = commonChartOptions();
  createChart("stores-chart", {
    type: "bar",
    data: {
      labels: values.map((row) => `${row.store_id} | ${row.store_name || ""}`),
      datasets: [{
        label: "Sales",
        data: values.map((row) => row.amount),
        backgroundColor: cssVar("--chart-bar"),
        borderRadius: 5,
      }],
    },
    options: {
      ...baseOptions,
      indexAxis: "y",
      plugins: { ...baseOptions.plugins, legend: { display: false } },
    },
  });
}

function renderOsa(rows = []) {
  const baseOptions = commonChartOptions();
  createChart("osa-chart", {
    type: "line",
    data: {
      labels: rows.map((row) => row.osa_date),
      datasets: [{
        label: "OSA %",
        data: rows.map((row) => (row.osa_pct == null ? null : Number(row.osa_pct))),
        borderColor: cssVar("--chart-osa"),
        backgroundColor: cssVar("--chart-osa-fill"),
        fill: true,
        tension: 0.3,
        spanGaps: false,
      }],
    },
    options: {
      ...baseOptions,
      scales: {
        ...baseOptions.scales,
        y: {
          min: 0,
          max: 100,
          ticks: {
            color: cssVar("--chart-tick"),
            callback: (value) => `${value}%`,
          },
          grid: { color: cssVar("--chart-grid") },
        },
      },
    },
  });

  if (!rows.length) {
    $("osa-table").innerHTML = buildTableHtml([], {
      emptyTitle: "No OSA records",
      emptyText: "No on-shelf availability rows found for this date range.",
    });
    return;
  }

  const body = rows.map((row) => {
    const hasOsa = row.osa_pct !== null && row.osa_pct !== undefined;
    const statusBadge = hasOsa
      ? renderBadgeLabel("EVALUATED", "status-completed")
      : renderBadgeLabel("NO DATA", "status-no-new-data");
    return `
      <tr>
        <td class="col-date">${escapeHtml(row.osa_date)}</td>
        <td>${statusBadge}</td>
        <td class="col-num">${hasOsa ? `${Number(row.osa_pct).toFixed(1)}%` : '<span class="cell-null">no data</span>'}</td>
        <td class="col-num">${row.evaluated_hours == null ? '<span class="cell-null">no data</span>' : escapeHtml(Number(row.evaluated_hours).toLocaleString())}</td>
      </tr>
    `;
  }).join("");

  $("osa-table").innerHTML = `
    <table class="data-table">
      <thead><tr><th>Date</th><th>Status</th><th class="col-num">OSA</th><th class="col-num">Evaluated hours</th></tr></thead>
      <tbody>${body}</tbody>
    </table>
  `;
}

function reRenderChartsForTheme() {
  if (state.summary) {
    renderTrend(state.summary.daily || []);
    renderDepartments(state.summary.departments || []);
    renderStores(state.summary.stores_with_data || []);
  }
  if (state.osa.length) {
    renderOsa(state.osa);
  }
}

// ---------------------------------------------------------------------------
// Dashboard data loading & Detail table pagination/sorting
// ---------------------------------------------------------------------------

function dates() {
  return { start: $("start-date").value, end: $("end-date").value };
}

function selectedStore() {
  return Number($("store-select").value || -1);
}

function setDates(latest, days = 30) {
  if (!latest) return;
  const end = dateObject(latest);
  const start = new Date(end);
  start.setDate(start.getDate() - days + 1);
  $("start-date").value = iso(start);
  $("end-date").value = latest;
}

function renderMetricChange(node, value) {
  if (value === null || value === undefined) {
    node.textContent = "No comparison data";
    node.className = "kpi-meta";
    return;
  }
  const num = Number(value);
  node.textContent = `${num >= 0 ? "+" : ""}${num.toFixed(1)}% vs previous day`;
  node.className = `kpi-meta ${num >= 0 ? "positive" : "negative"}`;
}

function getFilteredSortedDetailRows() {
  const raw = state.summary?.detail || [];
  const q = state.detailFilter.trim().toLowerCase();
  const filtered = q
    ? raw.filter((row) =>
        Object.values(row).some((val) => String(val ?? "").toLowerCase().includes(q))
      )
    : [...raw];

  const col = state.detailSortCol;
  if (col && filtered.length && col in filtered[0]) {
    const dir = state.detailSortDir === "asc" ? 1 : -1;
    filtered.sort((a, b) => {
      const av = a[col];
      const bv = b[col];
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      if (typeof av === "number" && typeof bv === "number") return (av - bv) * dir;
      return String(av).localeCompare(String(bv)) * dir;
    });
  }
  return filtered;
}

function renderDetailTable() {
  const rows = getFilteredSortedDetailRows();
  const total = rows.length;
  const totalPages = Math.max(1, Math.ceil(total / state.detailPageSize));
  state.detailPage = Math.max(1, Math.min(state.detailPage, totalPages));
  const start = (state.detailPage - 1) * state.detailPageSize;
  const pageRows = rows.slice(start, start + state.detailPageSize);

  const allCount = (state.summary?.detail || []).length;
  $("detail-count").textContent = allCount
    ? state.detailFilter.trim()
      ? `${total.toLocaleString()} matching of ${allCount.toLocaleString()} row(s)`
      : `${allCount.toLocaleString()} total row(s)`
    : "No rows loaded";
  $("download-detail").disabled = !rows.length;

  const container = $("detail-table");
  container.innerHTML = buildTableHtml(pageRows, {
    sortable: true,
    sortCol: state.detailSortCol,
    sortDir: state.detailSortDir,
    emptyTitle: "No sales detail rows",
    emptyText: state.detailFilter
      ? "No rows match your filter. Clear the search box to see all rows."
      : "No sales records were returned for the selected range.",
  });

  container.querySelectorAll("th[data-sort-col]").forEach((th) => {
    th.addEventListener("click", () => {
      const col = th.dataset.sortCol;
      if (state.detailSortCol === col) {
        state.detailSortDir = state.detailSortDir === "asc" ? "desc" : "asc";
      } else {
        state.detailSortCol = col;
        state.detailSortDir = "asc";
      }
      state.detailPage = 1;
      renderDetailTable();
    });
  });

  renderPagination($("detail-pagination"), {
    total,
    page: state.detailPage,
    pageSize: state.detailPageSize,
    onPage: (nextPage) => {
      state.detailPage = nextPage;
      renderDetailTable();
    },
  });
}

async function loadStores() {
  const result = await api("/api/stores");
  const select = $("store-select");
  select.innerHTML = '<option value="-1">All stores</option>';
  result.stores.forEach((store) => {
    const option = document.createElement("option");
    option.value = store.store_id;
    option.textContent = `${store.store_id} | ${store.store_name || ""}`;
    select.appendChild(option);
  });
  if (result.stores.length) {
    select.value = String(result.stores[0].store_id);
  }
}

async function loadLatest() {
  const query = state.uploadId
    ? `upload_id=${encodeURIComponent(state.uploadId)}`
    : `store_id=${selectedStore()}`;
  const result = await api(`/api/sales/latest?${query}`);
  state.latest = result.latest_date;
  setDates(state.latest, 30);
}

async function loadDashboard() {
  const { start, end } = dates();
  if (!start || !end || start > end) {
    toast("Choose a valid date range", "error");
    return;
  }

  setLoading(true, "Loading sales summary…");
  setStatus("Loading data…");
  try {
    const store = state.uploadId ? "" : `&store_id=${selectedStore()}`;
    const upload = state.uploadId ? `&upload_id=${encodeURIComponent(state.uploadId)}` : "";
    state.summary = await api(`/api/sales/summary?start=${start}&end=${end}${store}${upload}`);

    const sourceLabel = state.uploadId
      ? "CSV upload"
      : selectedStore() === -1
        ? "All stores"
        : $("store-select").selectedOptions[0]?.textContent || "Selected store";

    $("hero-subtitle").textContent =
      `${sourceLabel}  •  ${start} to ${end}  •  Latest data: ${state.summary.latest_date || "no data"}`;
    $("kpi-daily-sales").textContent = money(state.summary.daily_sales);
    $("kpi-daily-qty").textContent = integer(state.summary.daily_qty);
    $("kpi-total-sales").textContent = money(state.summary.total_sales);
    $("kpi-average").textContent = money(state.summary.average_per_day);
    renderMetricChange($("kpi-daily-change"), state.summary.previous_change_pct);
    renderMetricChange($("kpi-qty-change"), state.summary.qty_previous_change_pct);

    renderAlerts(state.summary.warnings || []);
    renderTrend(state.summary.daily || []);
    renderDepartments(state.summary.departments || []);
    renderStores(state.summary.stores_with_data || []);
    state.detailPage = 1;
    renderDetailTable();

    setStatus(`Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`);
  } catch (error) {
    renderAlerts([error.message], "error");
    toast(error.message, "error");
    setStatus("Load failed");
  } finally {
    setLoading(false);
  }
}

async function loadOsa() {
  if (state.source === "csv" || state.uploadId) {
    $("osa-table").innerHTML = `
      <div class="empty-state">
        <strong>Database mode required</strong>
        <p>On-shelf availability (OSA) is calculated from PostgreSQL data only.</p>
      </div>`;
    return;
  }
  const { start, end } = dates();
  try {
    setLoading(true, "Loading OSA data…");
    const result = await api(`/api/sales/osa?start=${start}&end=${end}&store_id=${selectedStore()}`);
    state.osa = result.osa || [];
    renderOsa(state.osa);
  } catch (error) {
    $("osa-table").innerHTML = `
      <div class="empty-state error">
        <strong>Could not load OSA data</strong>
        <p>${escapeHtml(error.message)}</p>
      </div>`;
  } finally {
    setLoading(false);
  }
}

async function uploadCsv(file) {
  if (!file) return;
  setLoading(true, "Uploading CSV…");
  try {
    const form = new FormData();
    form.append("file", file);
    const result = await api("/api/upload-csv", { method: "POST", body: form });
    state.uploadId = result.upload_id;
    state.source = "csv";
    state.latest = result.latest_date;
    $("store-select").disabled = true;
    setDates(state.latest, 30);
    await loadDashboard();
    toast(`CSV uploaded (${result.filename || "file"})`, "success");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setLoading(false);
  }
}

// ---------------------------------------------------------------------------
// Data Explorer (with server-side pagination)
// ---------------------------------------------------------------------------

async function loadExplorerColumns() {
  const dataset = $("explorer-dataset").selectedOptions[0];
  if (!dataset) return;

  try {
    const result = await api(`/api/explorer/columns?table=${encodeURIComponent(dataset.dataset.table)}`);
    state.explorerColumns = result.columns || [];

    $("explorer-date-col").innerHTML = '<option value="">No date filter</option>';
    state.explorerColumns.forEach((column) => {
      if (!["sales_date", "inventory_date", "date", "created_at", "updated_at", "checkpoint_date", "completed_at"]
        .includes(column.column_name)) return;
      const option = document.createElement("option");
      option.value = column.column_name;
      option.textContent = column.column_name;
      $("explorer-date-col").appendChild(option);
    });

    $("explorer-columns").innerHTML = state.explorerColumns.map((column, index) => `
      <label class="column-chip">
        <input type="checkbox" value="${escapeHtml(column.column_name)}" ${index < 8 ? "checked" : ""}>
        <span>${escapeHtml(column.column_name)}</span>
      </label>
    `).join("");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function loadExplorerDatasets() {
  try {
    const result = await api("/api/explorer/datasets");
    $("explorer-dataset").innerHTML = (result.datasets || []).map((dataset) => `
      <option data-table="${escapeHtml(dataset.table)}" value="${escapeHtml(dataset.table)}">
        ${escapeHtml(dataset.label)}
      </option>
    `).join("");
    await loadExplorerColumns();
  } catch (error) {
    toast(error.message, "error");
    $("explorer-table").innerHTML = `
      <div class="empty-state error">
        <strong>Datasets unavailable</strong>
        <p>${escapeHtml(error.message)}</p>
      </div>`;
  }
}

async function runExplorer(page = 1) {
  const table = $("explorer-dataset").value;
  if (!table) return;
  const pageSize = Number($("explorer-limit").value || 50);
  state.explorerPage = page;
  state.explorerPageSize = pageSize;
  const offset = (page - 1) * pageSize;

  const columns = [...document.querySelectorAll("#explorer-columns input:checked")]
    .map((input) => input.value);
  const params = new URLSearchParams({
    table,
    columns: columns.join(","),
    date_col: $("explorer-date-col").value,
    start: $("explorer-start").value,
    end: $("explorer-end").value,
    stores: $("explorer-stores").value,
    category: $("explorer-category").value,
    brand: $("explorer-brand").value,
    search: $("explorer-search").value,
    limit: String(pageSize),
    offset: String(offset),
  });

  try {
    setLoading(true, "Running explorer query…");
    const result = await api(`/api/explorer?${params}`);
    state.explorerRows = result.rows || [];
    state.explorerTotal = Number(result.count ?? state.explorerRows.length);

    $("explorer-count").textContent =
      `Matching rows: ${state.explorerTotal.toLocaleString()}  •  Page ${state.explorerPage} (${state.explorerRows.length.toLocaleString()} shown)`;
    $("explorer-table").innerHTML = buildTableHtml(state.explorerRows, {
      emptyTitle: "No rows matched your query",
      emptyText: "Adjust your filters or date range and run the query again.",
    });
    $("download-explorer").disabled = !state.explorerRows.length;

    renderPagination($("explorer-pagination"), {
      total: state.explorerTotal,
      page: state.explorerPage,
      pageSize: state.explorerPageSize,
      onPage: (nextPage) => runExplorer(nextPage),
    });
  } catch (error) {
    toast(error.message, "error");
    $("explorer-table").innerHTML = `
      <div class="empty-state error">
        <strong>Explorer query failed</strong>
        <p>${escapeHtml(error.message)}</p>
      </div>`;
  } finally {
    setLoading(false);
  }
}

// ---------------------------------------------------------------------------
// Pipeline Status (read-only public.etl_checkpoint)
// ---------------------------------------------------------------------------

async function loadPipelineCheckpoints() {
  setLoading(true, "Loading ETL checkpoints…");
  try {
    const result = await api("/api/etl/checkpoints?limit=200&offset=0");
    state.pipelineLoaded = true;
    if (!result.available) {
      state.pipelineRows = [];
      state.pipelineTotal = 0;
      $("pipeline-count").textContent = "public.etl_checkpoint is not present in this database.";
      $("pipeline-table").innerHTML = `
        <div class="empty-state">
          <strong>No checkpoint table found</strong>
          <p>The read-only ETL checkpoint table (public.etl_checkpoint) was not detected in the connected PostgreSQL database.</p>
        </div>`;
      $("download-pipeline").disabled = true;
      updatePipelineSummary([]);
      return;
    }
    state.pipelineRows = result.rows || [];
    state.pipelineTotal = Number(result.count ?? state.pipelineRows.length);
    state.pipelinePage = 1;
    updatePipelineSummary(state.pipelineRows);
    renderPipelineTable();
  } catch (error) {
    $("pipeline-count").textContent = "Unavailable";
    $("pipeline-table").innerHTML = `
      <div class="empty-state error">
        <strong>Could not load ETL checkpoints</strong>
        <p>${escapeHtml(error.message)}</p>
      </div>`;
    $("download-pipeline").disabled = true;
  } finally {
    setLoading(false);
  }
}

function updatePipelineSummary(rows) {
  let completed = 0;
  let failed = 0;
  let noData = 0;
  rows.forEach((row) => {
    const statusKey = Object.keys(row).find((k) => STATUS_COL_NAMES.has(k.toLowerCase()));
    if (!statusKey) return;
    const val = String(row[statusKey] ?? "").toUpperCase();
    if (["COMPLETED", "COMPLETE", "SUCCESS", "SUCCEEDED", "OK"].includes(val)) completed += 1;
    else if (["FAILED", "FAILURE", "ERROR", "ABORTED"].includes(val)) failed += 1;
    else if (["NO_NEW_DATA", "NO DATA", "EMPTY"].includes(val)) noData += 1;
  });
  $("pipe-total").textContent = rows.length.toLocaleString();
  $("pipe-completed").textContent = completed.toLocaleString();
  $("pipe-failed").textContent = failed.toLocaleString();
  $("pipe-nodata").textContent = noData.toLocaleString();
}

function renderPipelineTable() {
  const q = state.pipelineFilter.trim().toLowerCase();
  const filtered = q
    ? state.pipelineRows.filter((row) =>
        Object.values(row).some((v) => String(v ?? "").toLowerCase().includes(q))
      )
    : state.pipelineRows;
  const total = filtered.length;
  const totalPages = Math.max(1, Math.ceil(total / state.pipelinePageSize));
  state.pipelinePage = Math.max(1, Math.min(state.pipelinePage, totalPages));
  const start = (state.pipelinePage - 1) * state.pipelinePageSize;
  const pageRows = filtered.slice(start, start + state.pipelinePageSize);

  $("pipeline-count").textContent = total
    ? `Showing ${pageRows.length.toLocaleString()} of ${total.toLocaleString()} checkpoint(s)`
    : "No checkpoints matched";
  $("download-pipeline").disabled = !filtered.length;
  $("pipeline-table").innerHTML = buildTableHtml(pageRows, {
    emptyTitle: "No checkpoints found",
    emptyText: q ? "Clear your filter to view all checkpoints." : "No ETL checkpoint rows are available.",
  });
  renderPagination($("pipeline-pagination"), {
    total,
    page: state.pipelinePage,
    pageSize: state.pipelinePageSize,
    onPage: (nextPage) => {
      state.pipelinePage = nextPage;
      renderPipelineTable();
    },
  });
}

// ---------------------------------------------------------------------------
// Authentication & Admin Settings
// ---------------------------------------------------------------------------

function updateAuthUI() {
  const signedIn = state.auth.authenticated && state.auth.user;
  const pill = $("header-auth-pill");
  const label = $("header-auth-label");
  const sidebarLink = $("sidebar-admin-link");
  const sidebarLabel = $("sidebar-admin-label");

  pill.classList.toggle("signed-in", Boolean(signedIn));
  if (signedIn) {
    label.textContent = state.auth.user.display_name || state.auth.user.username;
    pill.href = "/admin/settings";
    sidebarLabel.textContent = "Admin settings";
    sidebarLink.href = "/admin/settings";
  } else {
    label.textContent = "Admin Login";
    pill.href = "/admin/login";
    sidebarLabel.textContent = "Admin sign in";
    sidebarLink.href = "/admin/login";
  }

  $("settings-logout-btn").classList.toggle("hidden", !signedIn);
  $("settings-auth-gate").classList.toggle("hidden", Boolean(signedIn));
  $("settings-content").classList.toggle("hidden", !signedIn);
}

async function fetchAuthState() {
  try {
    const data = await api("/api/auth/me");
    if (data.authenticated) {
      state.auth = {
        authenticated: true,
        user: data.user,
        session: data.session,
        csrfToken: data.csrf_token,
      };
      if (data.settings?.theme) {
        const stored = localStorage.getItem("dashboard_theme");
        if (!stored) {
          applyTheme(data.settings.theme, { persist: true, notify: true });
        }
      }
    } else {
      state.auth = { authenticated: false, user: null, session: null, csrfToken: null };
    }
  } catch {
    state.auth = { authenticated: false, user: null, session: null, csrfToken: null };
  }
  updateAuthUI();
}

function populateProfile() {
  const u = state.auth.user;
  if (!u) return;
  $("profile-username").textContent = u.username;
  $("profile-role").textContent = u.role || "admin";
  $("profile-last-login").textContent = formatDateTime(u.last_login_at);
  $("profile-session-exp").textContent = formatDateTime(state.auth.session?.expires_at);
  $("profile-display-name").value = u.display_name || u.username;
}

async function loadAdminSettingsData() {
  if (!state.auth.authenticated) return;
  populateProfile();
  await Promise.all([
    loadAdminStatus(),
    loadAdminSessions(),
    loadAdminUsers(),
    loadAdminAuditLogs(),
  ]);
}

async function loadAdminStatus() {
  try {
    const data = await api("/api/admin/status");
    const app = data.application || {};
    const pg = data.postgres || {};
    const sq = data.sqlite || {};
    const pgBadge = pg.status === "connected"
      ? renderBadgeLabel("CONNECTED", "status-completed")
      : pg.status === "not_configured"
        ? renderBadgeLabel("NOT CONFIGURED", "status-no-new-data")
        : renderBadgeLabel("UNAVAILABLE", "status-failed");
    const sqBadge = sq.status === "connected"
      ? renderBadgeLabel("CONNECTED", "status-completed")
      : renderBadgeLabel("ERROR", "status-failed");

    $("system-status-grid").innerHTML = `
      <div class="info-item"><span>Application</span><strong>${escapeHtml(app.name)} v${escapeHtml(app.version)}</strong></div>
      <div class="info-item"><span>Uptime / PID</span><strong>${escapeHtml(formatUptime(app.uptime_seconds))} (PID ${escapeHtml(app.worker_pid)})</strong></div>
      <div class="info-item"><span>PostgreSQL (Primary)</span><strong>${pgBadge} ${pg.latency_ms != null ? `(${escapeHtml(pg.latency_ms)} ms)` : ""}</strong></div>
      <div class="info-item"><span>PG Mode / Engine</span><strong>${pg.read_only ? "Read-Only" : "Unknown"} • ${escapeHtml(pg.engine || "—")}</strong></div>
      <div class="info-item"><span>SQLite (Admin Store)</span><strong>${sqBadge} ${escapeHtml(sq.journal_mode || "")}</strong></div>
      <div class="info-item"><span>SQLite Details</span><strong>${escapeHtml(sq.filename || "—")} • ${escapeHtml(formatBytes(sq.size_bytes))} • Schema v${escapeHtml(sq.schema_version ?? 0)}</strong></div>
      <div class="info-item"><span>Admins / Active Sessions</span><strong>${escapeHtml(sq.active_admin_count ?? 0)} active admin(s) • ${escapeHtml(sq.active_session_count ?? 0)} session(s)</strong></div>
      <div class="info-item"><span>Runtime / Session TTL</span><strong>Python ${escapeHtml(app.python_version || "—")} • ${escapeHtml(app.session_ttl_hours ?? 12)}h TTL</strong></div>
    `;
  } catch (error) {
    if (error.status === 401) {
      await fetchAuthState();
      return;
    }
    $("system-status-grid").innerHTML = `<div class="alert error">${escapeHtml(error.message)}</div>`;
  }
}

async function loadAdminSessions() {
  try {
    const data = await api("/api/admin/sessions");
    const sessions = data.sessions || [];
    if (!sessions.length) {
      $("sessions-table").innerHTML = buildTableHtml([], { emptyTitle: "No active sessions" });
      return;
    }
    const body = sessions.map((s) => `
      <tr>
        <td>${s.is_current ? renderBadgeLabel("CURRENT", "status-completed") : renderBadgeLabel("ACTIVE", "status-running")}</td>
        <td class="mono">${escapeHtml(s.ip_address)}</td>
        <td class="col-truncate" title="${escapeHtml(s.user_agent)}">${escapeHtml(s.user_agent)}</td>
        <td class="col-date">${escapeHtml(formatDateTime(s.last_seen_at))}</td>
        <td class="col-date">${escapeHtml(formatDateTime(s.expires_at))}</td>
        <td class="col-num">${
          s.is_current
            ? '<span class="cell-empty">Active</span>'
            : `<button class="danger-button btn-sm" type="button" data-revoke-session="${escapeHtml(s.id)}">Revoke</button>`
        }</td>
      </tr>
    `).join("");
    $("sessions-table").innerHTML = `
      <table class="data-table">
        <thead><tr><th>Session</th><th>IP Address</th><th>User Agent</th><th>Last seen</th><th>Expires</th><th class="col-num">Action</th></tr></thead>
        <tbody>${body}</tbody>
      </table>
    `;
    $("sessions-table").querySelectorAll("[data-revoke-session]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/admin/sessions/${encodeURIComponent(btn.dataset.revokeSession)}`, { method: "DELETE" });
          toast("Session revoked", "success");
          await loadAdminSessions();
        } catch (err) {
          toast(err.message, "error");
        }
      });
    });
  } catch (error) {
    $("sessions-table").innerHTML = `<div class="empty-state error"><p>${escapeHtml(error.message)}</p></div>`;
  }
}

async function loadAdminUsers() {
  try {
    const data = await api("/api/admin/users");
    const users = data.users || [];
    const currentId = state.auth.user?.id;
    const body = users.map((u) => `
      <tr>
        <td class="mono">${escapeHtml(u.username)}</td>
        <td>${escapeHtml(u.display_name || u.username)}</td>
        <td>${u.is_active ? renderBadgeLabel("ACTIVE", "status-completed") : renderBadgeLabel("DISABLED", "status-failed")}</td>
        <td>${u.is_initial_admin ? renderBadgeLabel("INITIAL", "status-no-new-data") : '<span class="cell-empty">Standard</span>'}</td>
        <td class="col-date">${escapeHtml(formatDateTime(u.last_login_at))}</td>
        <td class="col-date">${escapeHtml(formatDateTime(u.created_at))}</td>
        <td class="col-num">${
          u.id === currentId
            ? '<span class="cell-empty">You</span>'
            : `<button class="secondary-button btn-sm" type="button" data-toggle-user="${u.id}" data-next-active="${!u.is_active}">${u.is_active ? "Disable" : "Enable"}</button>`
        }</td>
      </tr>
    `).join("");
    $("admin-users-table").innerHTML = `
      <table class="data-table">
        <thead><tr><th>Username</th><th>Display name</th><th>Status</th><th>Bootstrap</th><th>Last login</th><th>Created</th><th class="col-num">Action</th></tr></thead>
        <tbody>${body}</tbody>
      </table>
    `;
    $("admin-users-table").querySelectorAll("[data-toggle-user]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const userId = Number(btn.dataset.toggleUser);
        const isActive = btn.dataset.nextActive === "true";
        try {
          await api(`/api/admin/users/${userId}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ is_active: isActive }),
          });
          toast(`Admin account ${isActive ? "enabled" : "disabled"}`, "success");
          await loadAdminUsers();
          await loadAdminStatus();
        } catch (err) {
          toast(err.message, "error");
        }
      });
    });
  } catch (error) {
    $("admin-users-table").innerHTML = `<div class="empty-state error"><p>${escapeHtml(error.message)}</p></div>`;
  }
}

async function loadAdminAuditLogs() {
  try {
    const data = await api("/api/admin/audit-logs?limit=30&offset=0");
    $("audit-table").innerHTML = buildTableHtml(data.logs || [], {
      emptyTitle: "No audit events",
      emptyText: "Security and settings actions will appear here.",
    });
  } catch (error) {
    $("audit-table").innerHTML = `<div class="empty-state error"><p>${escapeHtml(error.message)}</p></div>`;
  }
}

async function persistThemeIfAuthenticated(preference) {
  if (!state.auth.authenticated) return;
  try {
    await api("/api/admin/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ theme: preference }),
    });
    if (state.activeView === "settings") {
      setFormFeedback("theme-feedback", `Saved default theme preference: ${preference}.`, "success");
    }
  } catch (error) {
    if (state.activeView === "settings") {
      setFormFeedback("theme-feedback", error.message, "error");
    }
  }
}

async function handleLogout() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch {
    // Clear local state regardless.
  }
  state.auth = { authenticated: false, user: null, session: null, csrfToken: null };
  updateAuthUI();
  toast("Signed out", "success");
  switchView("dashboard");
}

// ---------------------------------------------------------------------------
// Navigation & Event Binding
// ---------------------------------------------------------------------------

async function switchView(viewName) {
  const validViews = ["dashboard", "explorer", "pipeline", "settings"];
  const target = validViews.includes(viewName) ? viewName : "dashboard";
  state.activeView = target;

  document.querySelectorAll(".nav-link").forEach((item) => {
    item.classList.toggle("active", item.dataset.view === target);
  });
  validViews.forEach((name) => {
    $(`${name}-view`).classList.toggle("hidden", name !== target);
  });

  if (target === "explorer" && !$("explorer-dataset").children.length) {
    await loadExplorerDatasets();
  }
  if (target === "pipeline" && !state.pipelineLoaded) {
    await loadPipelineCheckpoints();
  }
  if (target === "settings") {
    await fetchAuthState();
    if (state.auth.authenticated) await loadAdminSettingsData();
  }
}

function toggleSidebar() {
  const sidebar = $("sidebar");
  const backdrop = $("sidebar-backdrop");
  if (window.matchMedia("(max-width: 768px)").matches) {
    const open = sidebar.classList.toggle("mobile-open");
    backdrop.classList.toggle("open", open);
  } else {
    sidebar.classList.toggle("collapsed");
  }
}

function closeMobileSidebar() {
  $("sidebar").classList.remove("mobile-open");
  $("sidebar-backdrop").classList.remove("open");
}

function bind() {
  $("sidebar-toggle").addEventListener("click", toggleSidebar);
  $("sidebar-close").addEventListener("click", () => {
    if (window.matchMedia("(max-width: 768px)").matches) closeMobileSidebar();
    else $("sidebar").classList.add("collapsed");
  });
  $("sidebar-backdrop").addEventListener("click", closeMobileSidebar);

  document.querySelectorAll(".nav-link").forEach((button) => {
    button.addEventListener("click", () => switchView(button.dataset.view));
  });

  $("header-auth-pill").addEventListener("click", (event) => {
    if (state.auth.authenticated) {
      event.preventDefault();
      switchView("settings");
    }
  });
  $("sidebar-admin-link").addEventListener("click", (event) => {
    if (state.auth.authenticated) {
      event.preventDefault();
      closeMobileSidebar();
      switchView("settings");
    }
  });

  document.querySelectorAll(".tab").forEach((button) => {
    button.addEventListener("click", async () => {
      document.querySelectorAll(".tab").forEach((item) => {
        item.classList.remove("active");
        item.setAttribute("aria-selected", "false");
      });
      document.querySelectorAll(".tab-panel").forEach((panel) => panel.classList.remove("active"));
      button.classList.add("active");
      button.setAttribute("aria-selected", "true");
      document.querySelector(`[data-panel="${button.dataset.tab}"]`).classList.add("active");
      if (button.dataset.tab === "osa") await loadOsa();
    });
  });

  document.querySelectorAll(".seg").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".seg").forEach((item) => {
        item.classList.remove("active");
        item.setAttribute("aria-pressed", "false");
      });
      button.classList.add("active");
      button.setAttribute("aria-pressed", "true");
      state.source = button.dataset.source;
      state.uploadId = null;
      $("csv-label").classList.toggle("hidden", state.source !== "csv");
      $("store-select").disabled = state.source === "csv";
      if (state.source === "database") {
        loadLatest().then(loadDashboard).catch((err) => toast(err.message, "error"));
      }
    });
  });

  $("csv-file").addEventListener("change", (event) => uploadCsv(event.target.files[0]));
  $("store-select").addEventListener("change", () =>
    loadLatest().then(loadDashboard).catch((err) => toast(err.message, "error"))
  );

  document.querySelectorAll(".quick").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".quick").forEach((item) => {
        item.classList.remove("active");
        item.setAttribute("aria-pressed", "false");
      });
      button.classList.add("active");
      button.setAttribute("aria-pressed", "true");
      setDates(state.latest, Number(button.dataset.days));
      loadDashboard();
    });
  });

  $("start-date").addEventListener("change", loadDashboard);
  $("end-date").addEventListener("change", loadDashboard);

  $("refresh").addEventListener("click", async () => {
    try {
      await api("/api/refresh", { method: "POST" });
      await loadDashboard();
      if (state.activeView === "pipeline") await loadPipelineCheckpoints();
      toast("Data refreshed", "success");
    } catch (error) {
      toast(error.message, "error");
    }
  });

  // Sales Detail controls
  $("detail-search").addEventListener("input", (event) => {
    state.detailFilter = event.target.value;
    state.detailPage = 1;
    renderDetailTable();
  });
  $("detail-page-size").addEventListener("change", (event) => {
    state.detailPageSize = Number(event.target.value || 25);
    state.detailPage = 1;
    renderDetailTable();
  });
  $("download-detail").addEventListener("click", () =>
    csvDownload(getFilteredSortedDetailRows(), "sales-detail.csv", $("download-detail"))
  );

  // Explorer controls
  $("explorer-dataset").addEventListener("change", loadExplorerColumns);
  $("explorer-cols-all").addEventListener("click", () => {
    document.querySelectorAll("#explorer-columns input[type='checkbox']").forEach((cb) => {
      cb.checked = true;
    });
  });
  $("explorer-cols-default").addEventListener("click", () => {
    document.querySelectorAll("#explorer-columns input[type='checkbox']").forEach((cb, i) => {
      cb.checked = i < 8;
    });
  });
  $("explorer-reset").addEventListener("click", () => {
    ["explorer-start", "explorer-end", "explorer-stores", "explorer-category", "explorer-brand", "explorer-search"]
      .forEach((id) => { $(id).value = ""; });
    $("explorer-date-col").value = "";
    $("explorer-limit").value = "50";
  });
  $("run-explorer").addEventListener("click", () => runExplorer(1));
  $("explorer-limit").addEventListener("change", () => {
    if (state.explorerRows.length) runExplorer(1);
  });
  $("download-explorer").addEventListener("click", () =>
    csvDownload(state.explorerRows, "explorer-page.csv", $("download-explorer"))
  );

  // Pipeline controls
  $("pipeline-refresh").addEventListener("click", loadPipelineCheckpoints);
  $("pipeline-search").addEventListener("input", (event) => {
    state.pipelineFilter = event.target.value;
    state.pipelinePage = 1;
    renderPipelineTable();
  });
  $("download-pipeline").addEventListener("click", () => {
    const q = state.pipelineFilter.trim().toLowerCase();
    const rows = q
      ? state.pipelineRows.filter((r) =>
          Object.values(r).some((v) => String(v ?? "").toLowerCase().includes(q))
        )
      : state.pipelineRows;
    csvDownload(rows, "etl-checkpoints.csv", $("download-pipeline"));
  });

  // Admin Settings controls
  $("settings-logout-btn").addEventListener("click", handleLogout);
  $("status-refresh-btn").addEventListener("click", loadAdminStatus);
  $("audit-refresh-btn").addEventListener("click", loadAdminAuditLogs);

  $("profile-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    setFormFeedback("profile-feedback", "");
    try {
      const data = await api("/api/admin/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ display_name: $("profile-display-name").value.trim() }),
      });
      state.auth.user = data.user;
      updateAuthUI();
      populateProfile();
      setFormFeedback("profile-feedback", "Profile updated.", "success");
    } catch (error) {
      setFormFeedback("profile-feedback", error.message, "error");
    }
  });

  $("password-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    setFormFeedback("password-feedback", "");
    const current_password = $("pw-current").value;
    const new_password = $("pw-new").value;
    const confirm_password = $("pw-confirm").value;
    if (new_password !== confirm_password) {
      setFormFeedback("password-feedback", "New password and confirmation do not match.", "error");
      return;
    }
    try {
      const res = await api("/api/auth/change-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current_password, new_password, confirm_password }),
      });
      $("password-form").reset();
      setFormFeedback(
        "password-feedback",
        `Password updated. Revoked ${res.revoked_other_sessions} other active session(s).`,
        "success"
      );
      await loadAdminSessions();
      await loadAdminAuditLogs();
    } catch (error) {
      setFormFeedback("password-feedback", error.message, "error");
    }
  });

  $("revoke-other-sessions").addEventListener("click", async () => {
    try {
      const res = await api("/api/admin/sessions/revoke-others", { method: "POST" });
      toast(`Revoked ${res.revoked} other session(s).`, "success");
      await loadAdminSessions();
      await loadAdminStatus();
    } catch (error) {
      toast(error.message, "error");
    }
  });

  $("create-admin-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    setFormFeedback("create-admin-feedback", "");
    const username = $("new-admin-username").value.trim();
    const display_name = $("new-admin-display").value.trim() || null;
    const password = $("new-admin-password").value;
    const confirm_password = $("new-admin-confirm").value;
    if (password !== confirm_password) {
      setFormFeedback("create-admin-feedback", "Passwords do not match.", "error");
      return;
    }
    try {
      await api("/api/admin/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, display_name, password, confirm_password }),
      });
      $("create-admin-form").reset();
      setFormFeedback("create-admin-feedback", `Admin account '${username}' created.`, "success");
      await loadAdminUsers();
      await loadAdminStatus();
      await loadAdminAuditLogs();
    } catch (error) {
      setFormFeedback("create-admin-feedback", error.message, "error");
    }
  });

  window.addEventListener("themechange", reRenderChartsForTheme);
}

async function init() {
  initTheme(persistThemeIfAuthenticated);
  bind();
  await fetchAuthState();

  const path = window.location.pathname;
  if (path === "/admin" || path === "/admin/settings") {
    await switchView("settings");
  }

  try {
    await loadStores();
    await loadLatest();
    await loadDashboard();
  } catch (error) {
    renderAlerts([error.message, "Use CSV upload if the database is unavailable."], "error");
    toast(error.message, "error");
    setStatus("Database unavailable");
  }
}

init();
