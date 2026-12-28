import { applyTheme, initTheme } from "/frontend/js/theme.js?v=2.3";

const $ = (id) => document.getElementById(id);

function getSafeNextUrl() {
  const raw = new URLSearchParams(window.location.search).get("next") || "/admin/settings";
  if (
    raw.startsWith("/") &&
    !raw.startsWith("//") &&
    !raw.startsWith("/\\") &&
    !raw.startsWith("/admin/login") &&
    raw !== "/login" &&
    !raw.startsWith("/login?")
  ) {
    return raw;
  }
  return "/admin/settings";
}

function showError(message) {
  const box = $("login-error");
  box.textContent = message;
  box.classList.remove("hidden");
}

function clearError() {
  $("login-error").classList.add("hidden");
  $("login-error").textContent = "";
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 12000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { credentials: "same-origin", ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function checkExistingSession() {
  try {
    const res = await fetchWithTimeout("/api/auth/me", {}, 8000);
    if (!res.ok) return;
    const data = await res.json();
    if (data.authenticated) {
      if (data.settings?.theme) applyTheme(data.settings.theme, { persist: true, notify: false });
      window.location.replace(getSafeNextUrl());
    }
  } catch {
    // Allow user to proceed with login.
  }
}

async function handleLogin(event) {
  event.preventDefault();
  clearError();

  const username = $("login-username").value.trim();
  const password = $("login-password").value;
  if (!username || !password) {
    showError("Please enter both your username and password.");
    return;
  }

  const button = $("login-submit");
  const label = button.querySelector(".button-label");
  button.disabled = true;
  button.classList.add("is-loading");
  label.textContent = "Signing in…";

  try {
    const response = await fetchWithTimeout(
      "/api/auth/login",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      },
      15000
    );
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      showError(body.detail || "Sign in failed. Please check your credentials.");
      return;
    }
    if (body.settings?.theme) {
      applyTheme(body.settings.theme, { persist: true, notify: false });
    }
    const sessionCheck = await fetchWithTimeout("/api/auth/me", {}, 8000);
    const session = sessionCheck.ok ? await sessionCheck.json().catch(() => ({})) : {};
    if (!session.authenticated) {
      showError("Sign-in was accepted, but the session could not be established. Check the server cookie settings and try again.");
      return;
    }
    window.location.replace(getSafeNextUrl());
  } catch (err) {
    if (err.name === "AbortError") {
      showError("Sign in request timed out. Please try again.");
    } else {
      showError("Network error while contacting the server. Please try again.");
    }
  } finally {
    button.disabled = false;
    button.classList.remove("is-loading");
    label.textContent = "Sign in";
  }
}

initTheme();
checkExistingSession();

$("login-form").addEventListener("submit", handleLogin);

$("toggle-password").addEventListener("click", () => {
  const input = $("login-password");
  const isPassword = input.type === "password";
  input.type = isPassword ? "text" : "password";
  $("toggle-password").setAttribute("aria-label", isPassword ? "Hide password" : "Show password");
});
