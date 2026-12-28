/**
 * Centralized theme manager supporting Light, Dark, and System modes.
 * Persists preference in localStorage and listens to OS preference changes.
 */
export const THEME_STORAGE_KEY = "dashboard_theme";
export const VALID_THEMES = ["system", "light", "dark"];

const mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");

export function getThemePreference() {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    return VALID_THEMES.includes(saved) ? saved : "system";
  } catch {
    return "system";
  }
}

export function resolveTheme(preference) {
  if (preference === "light" || preference === "dark") return preference;
  return mediaQuery.matches ? "dark" : "light";
}

export function applyTheme(preference = getThemePreference(), { persist = true, notify = true } = {}) {
  const safePref = VALID_THEMES.includes(preference) ? preference : "system";
  const resolved = resolveTheme(safePref);

  document.documentElement.dataset.theme = resolved;
  document.documentElement.dataset.themePreference = safePref;
  document.documentElement.style.colorScheme = resolved;

  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, safePref);
    } catch {
      // Ignore storage errors (private mode / quota).
    }
  }

  document.querySelectorAll("[data-theme-choice]").forEach((button) => {
    const isActive = button.dataset.themeChoice === safePref;
    button.classList.toggle("active", isActive);
    button.setAttribute("aria-pressed", String(isActive));
  });

  document.querySelectorAll("[data-theme-select]").forEach((select) => {
    if (select.value !== safePref) select.value = safePref;
  });

  if (notify) {
    window.dispatchEvent(
      new CustomEvent("themechange", {
        detail: { preference: safePref, resolved },
      })
    );
  }
  return resolved;
}

export function initTheme(onThemeChange) {
  applyTheme(getThemePreference(), { persist: false, notify: false });

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-theme-choice]");
    if (!button) return;
    const pref = button.dataset.themeChoice;
    applyTheme(pref);
    if (typeof onThemeChange === "function") onThemeChange(pref);
  });

  document.addEventListener("change", (event) => {
    const select = event.target.closest("[data-theme-select]");
    if (!select) return;
    const pref = select.value;
    applyTheme(pref);
    if (typeof onThemeChange === "function") onThemeChange(pref);
  });

  const handleSystemChange = () => {
    if (getThemePreference() === "system") {
      applyTheme("system", { persist: false, notify: true });
    }
  };

  if (typeof mediaQuery.addEventListener === "function") {
    mediaQuery.addEventListener("change", handleSystemChange);
  } else if (typeof mediaQuery.addListener === "function") {
    mediaQuery.addListener(handleSystemChange);
  }
}
