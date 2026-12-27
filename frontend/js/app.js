const state = {
  source: "database",
  uploadId: null,
  latest: null,
  summary: null,
  osa: [],
  charts: {},
  explorerRows: [],
  explorerColumns: [],
};

const $ = (id) => document.getElementById(id);
const money = (value) =>
  `${Number(value || 0).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })} BBD`;
const number = (value) =>
  Number(value || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });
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

async function api(url, options = {}) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(body.detail || `Request failed (${response.status})`);
  }
  return body;
}

function setLoading(isLoading) {
  $("loading").classList.toggle("hidden", !isLoading);
}

function toast(message, isError = false) {
  const node = $("toast");
  node.textContent = message;
  node.style.background = isError ? "#DC2626" : "#14213D";
  node.classList.remove("hidden");
  setTimeout(() => node.classList.add("hidden"), 3500);
}

function setStatus(message) {
  $("sidebar-status").textContent = message;
  $("last-updated").textContent = message;
}

function setDates(latest, days = 30) {
  if (!latest) return;
  const end = dateObject(latest);
  const start = new Date(end);
  start.setDate(start.getDate() - days + 1);
  $("start-date").value = iso(start);
  $("end-date").value = latest;
}

function dates() {
  return { start: $("start-date").value, end: $("end-date").value };
}

function selectedStore() {
  return Number($("store-select").value || -1);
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

function renderAlerts(messages = []) {
  $("alerts").innerHTML = messages
    .map((message) => `<div class="alert">${escapeHtml(message)}</div>`)
    .join("");
}

function renderMetricChange(node, value) {
  node.textContent = value == null
    ? "No data"
    : `${value >= 0 ? "+" : ""}${Number(value).toFixed(1)}% vs comparison`;
  node.className = value == null ? "" : value >= 0 ? "positive" : "negative";
}

function chart(id, config) {
  if (state.charts[id]) state.charts[id].destroy();
  state.charts[id] = new Chart($(id), config);
}

function commonChartOptions() {
  return {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { labels: { color: "#64748B", usePointStyle: true } },
      tooltip: { mode: "index", intersect: false },
    },
    scales: {
      x: { grid: { display: false }, ticks: { color: "#64748B" } },
      y: { grid: { color: "#E2E8F0" }, ticks: { color: "#64748B" } },
    },
  };
}

function renderTrend(rows) {
  const labels = rows.map((row) => row.sale_date);
  const values = rows.map((row) =>
    row.amount == null ? null : Number(row.amount));
  const average = values.map((_, index) => {
    const window = values
      .slice(Math.max(0, index - 6), index + 1)
      .filter((value) => value != null);
    return window.length >= 5
      ? window.reduce((total, value) => total + value, 0) / window.length
      : null;
  });

  chart("trend-chart", {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          label: "Daily sales",
          data: values,
          backgroundColor: "#2878D0",
          borderRadius: 5,
          order: 2,
        },
        {
          type: "line",
          label: "7-day average",
          data: average,
          borderColor: "#D97706",
          backgroundColor: "rgba(217,119,6,.08)",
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

function renderDepartments(rows) {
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
  const barOptions = {
    ...commonChartOptions(),
    indexAxis: "y",
    plugins: { legend: { display: false } },
  };

  chart("department-chart", {
    type: "bar",
    data: {
      labels: topDepartments.map((row) => row.department),
      datasets: [{
        label: "Sales",
        data: topDepartments.map((row) => row.amount),
        backgroundColor: "#2878D0",
        borderRadius: 5,
      }],
    },
    options: barOptions,
  });

  chart("movers-chart", {
    type: "bar",
    data: {
      labels: movers.map((row) => row.department),
      datasets: [{
        label: "Change",
        data: movers.map((row) => row.change),
        backgroundColor: movers.map((row) =>
          Number(row.change) < 0 ? "#DC2626" : "#16A34A"),
        borderRadius: 5,
      }],
    },
    options: barOptions,
  });
}

function renderStores(rows) {
  const values = rows.slice(0, 20).reverse();
  chart("stores-chart", {
    type: "bar",
    data: {
      labels: values.map((row) =>
        `${row.store_id} | ${row.store_name || ""}`),
      datasets: [{
        label: "Sales",
        data: values.map((row) => row.amount),
        backgroundColor: "#2878D0",
        borderRadius: 5,
      }],
    },
    options: {
      ...commonChartOptions(),
      indexAxis: "y",
      plugins: { legend: { display: false } },
    },
  });
}

function renderOsa(rows) {
  chart("osa-chart", {
    type: "line",
    data: {
      labels: rows.map((row) => row.osa_date),
      datasets: [{
        label: "OSA %",
        data: rows.map((row) =>
          row.osa_pct == null ? null : Number(row.osa_pct)),
        borderColor: "#16A34A",
        backgroundColor: "rgba(22,163,74,.1)",
        fill: true,
        tension: 0.3,
        spanGaps: false,
      }],
    },
    options: {
      ...commonChartOptions(),
      scales: {
        ...commonChartOptions().scales,
        y: {
          min: 0,
          max: 100,
          ticks: { color: "#64748B", callback: (value) => `${value}%` },
          grid: { color: "#E2E8F0" },
        },
      },
    },
  });

  const body = rows.map((row) => `
    <tr>
      <td>${escapeHtml(row.osa_date)}</td>
      <td>${row.osa_pct == null ? "no data" : `${Number(row.osa_pct).toFixed(1)}%`}</td>
      <td>${row.evaluated_hours == null ? "no data" : escapeHtml(row.evaluated_hours)}</td>
    </tr>
  `).join("");
  $("osa-table").innerHTML = `
    <table>
      <thead><tr><th>Date</th><th>OSA</th><th>Evaluated hours</th></tr></thead>
      <tbody>${body}</tbody>
    </table>
  `;
}

function tableHtml(rows) {
  if (!rows.length) return '<div class="empty">No matching rows.</div>';
  const columns = Object.keys(rows[0]);
  const headers = columns
    .map((column) => `<th>${escapeHtml(column.replaceAll("_", " "))}</th>`)
    .join("");
  const body = rows.map((row) => `
    <tr>${columns.map((column) =>
      `<td>${escapeHtml(row[column])}</td>`).join("")}</tr>
  `).join("");
  return `<table><thead><tr>${headers}</tr></thead><tbody>${body}</tbody></table>`;
}

function csvDownload(rows, filename, button = null) {
  if (!rows.length) return;
  const label = button?.querySelector(".button-label");
  const originalLabel = label?.textContent;
  const objectUrl = URL.createObjectURL(new Blob([
    "\ufeff" + buildCsv(rows),
  ], { type: "text/csv" }));

  if (button) {
    button.disabled = true;
    button.classList.add("is-loading");
    button.setAttribute("aria-busy", "true");
    if (label) label.textContent = "Preparing...";
  }

  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = filename;
  link.click();
  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
    if (!button) return;
    button.disabled = false;
    button.classList.remove("is-loading");
    button.removeAttribute("aria-busy");
    if (label) label.textContent = originalLabel;
  }, 250);
}

function buildCsv(rows) {
  const columns = Object.keys(rows[0]);
  const csvRows = rows.map((row) => columns.map((column) =>
    `"${String(row[column] ?? "").replaceAll('"', '""')}"`).join(","));
  return [columns.join(","), ...csvRows].join("\n");
}

async function loadDashboard() {
  const { start, end } = dates();
  if (!start || !end || start > end) {
    toast("Choose a valid date range", true);
    return;
  }

  setLoading(true);
  setStatus("Loading data...");
  try {
    const store = state.uploadId ? "" : `&store_id=${selectedStore()}`;
    const upload = state.uploadId
      ? `&upload_id=${encodeURIComponent(state.uploadId)}`
      : "";
    state.summary = await api(
      `/api/sales/summary?start=${start}&end=${end}${store}${upload}`
    );

    const sourceLabel = state.uploadId
      ? "CSV upload"
      : selectedStore() === -1
        ? "All stores"
        : $("store-select").selectedOptions[0].textContent;
    $("hero-subtitle").textContent =
      `${sourceLabel} | ${start} - ${end} | Last data ${state.summary.latest_date || "no data"}`;
    $("kpi-daily-sales").textContent = money(state.summary.daily_sales);
    $("kpi-daily-qty").textContent = number(state.summary.daily_qty);
    $("kpi-total-sales").textContent = money(state.summary.total_sales);
    $("kpi-average").textContent = money(state.summary.average_per_day);
    renderMetricChange($("kpi-daily-change"), state.summary.previous_change_pct);
    renderMetricChange($("kpi-qty-change"), null);
    renderAlerts(state.summary.warnings);
    renderTrend(state.summary.daily);
    renderDepartments(state.summary.departments);
    renderStores(state.summary.stores_with_data || []);
    $("detail-table").innerHTML = tableHtml(state.summary.detail);
    setStatus(`Updated ${new Date().toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
    })}`);
  } catch (error) {
    renderAlerts([error.message]);
    toast(error.message, true);
    setStatus("Load failed");
  } finally {
    setLoading(false);
  }
}

async function loadOsa() {
  if (state.source === "csv" || state.uploadId) {
    $("osa-table").innerHTML =
      '<div class="empty">OSA is available for database data only.</div>';
    return;
  }

  const { start, end } = dates();
  try {
    const result = await api(
      `/api/sales/osa?start=${start}&end=${end}&store_id=${selectedStore()}`
    );
    state.osa = result.osa;
    renderOsa(state.osa);
  } catch (error) {
    $("osa-table").innerHTML =
      `<div class="empty">${escapeHtml(error.message)}</div>`;
  }
}

async function uploadCsv(file) {
  if (!file) return;
  setLoading(true);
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
    toast("CSV uploaded");
  } catch (error) {
    toast(error.message, true);
  } finally {
    setLoading(false);
  }
}

async function loadExplorerColumns() {
  const dataset = $("explorer-dataset").selectedOptions[0];
  if (!dataset) return;

  const result = await api(
    `/api/explorer/columns?table=${encodeURIComponent(dataset.dataset.table)}`
  );
  state.explorerColumns = result.columns;
  $("explorer-date-col").innerHTML = '<option value="">No date filter</option>';
  result.columns.forEach((column) => {
    if (!["sales_date", "inventory_date", "date", "created_at", "updated_at"]
      .includes(column.column_name)) return;
    const option = document.createElement("option");
    option.value = column.column_name;
    option.textContent = column.column_name;
    $("explorer-date-col").appendChild(option);
  });
  $("explorer-columns").innerHTML = result.columns.map((column, index) => `
    <label>
      <input type="checkbox" value="${escapeHtml(column.column_name)}" ${index < 8 ? "checked" : ""}>
      ${escapeHtml(column.column_name)}
    </label>
  `).join("");
}

async function loadExplorerDatasets() {
  try {
    const result = await api("/api/explorer/datasets");
    $("explorer-dataset").innerHTML = result.datasets.map((dataset) => `
      <option data-table="${escapeHtml(dataset.table)}" value="${escapeHtml(dataset.table)}">
        ${escapeHtml(dataset.label)}
      </option>
    `).join("");
    await loadExplorerColumns();
  } catch (error) {
    toast(error.message, true);
  }
}

async function runExplorer() {
  const table = $("explorer-dataset").value;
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
    limit: $("explorer-limit").value,
  });

  try {
    setLoading(true);
    const result = await api(`/api/explorer?${params}`);
    state.explorerRows = result.rows;
    $("explorer-count").textContent =
      `Matching rows: ${Number(result.count).toLocaleString()} | showing ${result.rows.length.toLocaleString()}`;
    $("explorer-table").innerHTML = tableHtml(result.rows);
    $("download-explorer").classList.toggle("hidden", !result.rows.length);
  } catch (error) {
    toast(error.message, true);
  } finally {
    setLoading(false);
  }
}

function bind() {
  $("sidebar-toggle").addEventListener("click", () => {
    const collapsed = $("sidebar").classList.toggle("collapsed");
    $("sidebar-toggle").textContent = collapsed ? ">" : "<";
  });

  document.querySelectorAll(".nav-link").forEach((button) => {
    button.addEventListener("click", async () => {
      document.querySelectorAll(".nav-link").forEach((item) =>
        item.classList.remove("active"));
      button.classList.add("active");
      const isExplorer = button.dataset.view === "explorer";
      $("dashboard-view").classList.toggle("hidden", isExplorer);
      $("explorer-view").classList.toggle("hidden", !isExplorer);
      if (isExplorer && !$("explorer-dataset").children.length) {
        await loadExplorerDatasets();
      }
    });
  });

  document.querySelectorAll(".tab").forEach((button) => {
    button.addEventListener("click", async () => {
      document.querySelectorAll(".tab").forEach((item) =>
        item.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((panel) =>
        panel.classList.remove("active"));
      button.classList.add("active");
      document
        .querySelector(`[data-panel="${button.dataset.tab}"]`)
        .classList.add("active");
      if (button.dataset.tab === "osa") await loadOsa();
    });
  });

  document.querySelectorAll(".seg").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".seg").forEach((item) =>
        item.classList.remove("active"));
      button.classList.add("active");
      state.source = button.dataset.source;
      state.uploadId = null;
      $("csv-label").classList.toggle("hidden", state.source !== "csv");
      $("store-select").disabled = state.source === "csv";
      if (state.source === "database") {
        loadLatest()
          .then(loadDashboard)
          .catch((error) => toast(error.message, true));
      }
    });
  });

  $("csv-file").addEventListener("change", (event) =>
    uploadCsv(event.target.files[0]));
  $("store-select").addEventListener("change", () =>
    loadLatest().then(loadDashboard).catch((error) => toast(error.message, true)));

  document.querySelectorAll(".quick").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".quick").forEach((item) =>
        item.classList.remove("active"));
      button.classList.add("active");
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
      toast("Data refreshed");
    } catch (error) {
      toast(error.message, true);
    }
  });
  $("download-detail").addEventListener("click", () =>
    csvDownload(state.summary?.detail || [], "sales-detail.csv", $("download-detail")));
  $("explorer-dataset").addEventListener("change", loadExplorerColumns);
  $("run-explorer").addEventListener("click", runExplorer);
  $("download-explorer").addEventListener("click", () =>
    csvDownload(state.explorerRows, "explorer.csv"));
}

async function init() {
  bind();
  try {
    await loadStores();
    await loadLatest();
    await loadDashboard();
  } catch (error) {
    renderAlerts([error.message, "Use CSV upload if the database is unavailable."]);
    toast(error.message, true);
    setStatus("Database unavailable");
  }
}

init();
