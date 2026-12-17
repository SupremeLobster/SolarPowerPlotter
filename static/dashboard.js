import {
  charts,
  readingsCleared,
  clearReadings,
  prepareShell,
  saveChart,
} from "./offline.js";
import { subscribe } from "./live.js";
import { createEnergy } from "./energy.js";
import { t } from "./language.js";
import { createChart } from "./chart.js";
import "./install.js";

/** @typedef {import("./chart.js").ChartData} ChartData */

/** Look up a required dashboard element. @param {string} selector */
const $ = (selector) =>
  /** @type {HTMLElement} */ (document.querySelector(selector));
const day = /** @type {HTMLInputElement} */ ($("#day"));
const energy = createEnergy((date) => {
  day.value = date;
  selectRange(null);
  $("#chart").scrollIntoView({ block: "center" });
}, lockDashboard);
const numbers = new Intl.NumberFormat(t.locale);
/** Format a reading or sample count. @param {number} value */
const format = (value) => numbers.format(value);
/** Use the inverter timezone for labels. @param {Intl.DateTimeFormatOptions} options */
const madrid = (options) =>
  new Intl.DateTimeFormat(t.locale, { timeZone: "Europe/Madrid", ...options });
const tick = madrid({ hour: "2-digit", minute: "2-digit" });
const clock = madrid({ timeStyle: "medium" });
const date = madrid({ dateStyle: "medium" });
const chart = createChart($("#chart"), { format, clock, tick });
let hours = 1;
/** @type {number | undefined} */
let timer;
/** @type {AbortController | null} */
let controller = null;

const systemTheme = matchMedia("(prefers-color-scheme: dark)");
const theme = /** @type {HTMLSelectElement} */ ($("#theme"));

/** Resolve the selected mode and redraw the chart only if the palette changed. */
function applyTheme() {
  const dark =
    theme.value === "system" ? systemTheme.matches : theme.value === "dark";
  const root = document.documentElement;
  if (root.classList.contains(dark ? "dark" : "light")) return;
  root.classList.toggle("dark", dark);
  root.classList.toggle("light", !dark);
  $('meta[name="theme-color"]').setAttribute(
    "content",
    getComputedStyle(root).getPropertyValue("--bg").trim(),
  );
  chart.draw();
}

/** Restore the preference, including choices saved by the old dark-mode button. */
function restoreTheme() {
  if (!theme.isConnected) return; // Logout removes the dashboard before navigation.
  const saved = localStorage.getItem("theme");
  theme.value = saved === "light" || saved === "dark" ? saved : "system";
  const label = theme.selectedOptions[0].text;
  $(".theme span").textContent = label;
  $(".theme").title = t.theme + " · " + label;
  for (const icon of document.querySelectorAll(".theme [data-mode]"))
    icon.toggleAttribute(
      "hidden",
      icon.getAttribute("data-mode") !== theme.value,
    );
  applyTheme();
}

/** Share the selection with other tabs and installed windows on this origin. */
theme.onchange = () => {
  localStorage.setItem("theme", theme.value);
  restoreTheme();
};
window.addEventListener("storage", (event) => {
  if (event.key === "theme" || event.key === null) restoreTheme();
});
restoreTheme();
systemTheme.addEventListener("change", applyTheme);
window.addEventListener("focus", applyTheme);
window.addEventListener("pageshow", restoreTheme);

/** Update the summary and chart from one history response. @param {ChartData} data */
function render(data) {
  const { points, live, end, average, count } = data;
  day.min = data.earliest;
  day.max = data.today;
  const stamp = count ? points[points.length - 1][0] * 1000 : 0;
  $("#status").textContent = day.value
    ? t.history
    : live
      ? t.live
      : count
        ? t.historical
        : t.offline;
  $("#status").classList.toggle("live", live);
  $("#label").textContent = day.value
    ? t.lastDay
    : live || !count
      ? t.current
      : t.last;
  $("#stamp").textContent = count
    ? live
      ? t.updated.replace("{time}", clock.format(stamp))
      : date.format(stamp) + " · " + clock.format(stamp)
    : day.value
      ? date.format(new Date(day.value))
      : t.waiting;
  $("#power").textContent = count ? format(points[points.length - 1][1]) : "—";
  $("#peak").textContent = count
    ? format(Math.max(...points.map((p) => p[1]))) + " W"
    : "—";
  $("#average").textContent =
    average !== undefined ? format(average) + " W" : "—";
  $("#count").textContent = count ? format(count) : "—";
  $("#empty").hidden = !!count;
  $("#empty").textContent = day.value ? t.emptyDay : t.empty;
  chart.update(data, hours);
}

let signingOut = false;
let offline = false;
let lastInterruption = -Infinity;
void prepareShell().catch(() => {});
/** Cancel pending reads and hide private data before requesting QTS logout. */
$("#logout").onclick = async function startLogout() {
  signingOut = true;
  energy.stop();
  clearReadings();
  disconnect();
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  status.textContent = t.loggingOut;
  document.body.replaceChildren(status);
  try {
    const response = await fetch("/auth/qts/logout", {
      method: "POST",
      headers: { "X-Solarview-Action": "logout" },
      redirect: "error",
      signal: AbortSignal.timeout(20000),
    });
    if (response.ok || response.status === 503) {
      location.replace("/login");
      return;
    }
  } catch {}
  status.textContent = t.retryConnection;
  const retry = document.createElement("button");
  retry.textContent = t.retry;
  retry.id = "logout";
  retry.onclick = startLogout;
  document.body.append(retry);
};

/** Stop the current stream or historical request and its session checks. */
function disconnect() {
  clearTimeout(timer);
  controller?.abort();
  controller = null;
}

/** Stream live ranges and fetch completed calendar days only once. */
async function refresh(verified = false) {
  disconnect();
  if (signingOut || document.hidden) return;
  if (offline || (!verified && !navigator.onLine)) {
    showSaved();
    return;
  }
  const current = (controller = new AbortController());
  const query = day.value ? "date=" + day.value : "hours=" + hours;
  $("#download").setAttribute("href", "/api/history?" + query + "&format=csv");

  /** Apply only the current range and retire today's stream when Madrid passes midnight.
   * @param {ChartData} history
   */
  function display(history) {
    if (current !== controller) return;
    $("#cached").hidden = true;
    $("#download").hidden = false;
    $("#language").removeAttribute("disabled");
    saveChart(query, history);
    render(history);
    void energy.update(day.value || history.today, false);
    document.body.hidden = document.hidden;
    if (day.value && day.value < history.today) {
      current.abort();
      timer = setTimeout(checkSession, 15000);
    }
  }

  if (!day.value || day.value === day.max) {
    subscribe(query, current.signal, display, lockDashboard, interrupted);
    return;
  }
  const timeout = setTimeout(() => current.abort(), 10000);
  try {
    const response = await fetch("/api/history?" + query, {
      signal: current.signal,
      cache: "no-store",
    });
    if (current !== controller) return;
    if (response.status === 401 || response.status === 403)
      return lockDashboard();
    if (!response.ok) throw Error(String(response.status));
    const history = await response.json();
    if (current !== controller) return;
    display(history);
    // A date restored after a page reload can precede the first calendar bounds.
    if (day.value === history.today)
      subscribe(query, current.signal, display, lockDashboard, interrupted);
  } catch {
    if (current === controller) showSaved();
  } finally {
    clearTimeout(timeout);
  }
}

/** Show only snapshots from this browser. Never present an old sample as live. */
function showSaved() {
  if (signingOut) return;
  disconnect();
  offline = true;
  if (document.hidden) return;
  const saved = charts();
  const snapshot = saved[day.value ? "date=" + day.value : "hours=" + hours];
  const latest = Object.values(saved).sort((a, b) =>
    b.today.localeCompare(a.today),
  )[0];
  const today = latest?.today ?? new Date().toISOString().slice(0, 10);
  render(
    snapshot
      ? { ...snapshot, live: false }
      : {
          start: 0,
          end: 1,
          today,
          earliest: latest?.earliest ?? "",
          points: [],
          live: false,
        },
  );
  if (!snapshot) {
    chart.update(null, hours);
    $("#empty").textContent = t.uncached;
    $("#stamp").textContent = "—";
  }
  $("#status").textContent = t.offline;
  $("#cached").hidden = false;
  $("#download").hidden = true;
  $("#language").toggleAttribute("disabled", true);
  void energy.update(day.value || today, true);
  document.body.hidden = false;
  timer = setTimeout(checkSession, 15000);
}

/** EventSource hides HTTP status codes. Ask QTS before retrying a failed stream. */
function interrupted() {
  showSaved();
  // Let the scheduled check handle repeated failures behind a broken SSE proxy.
  if (navigator.onLine && performance.now() - lastInterruption >= 5000) {
    lastInterruption = performance.now();
    void checkSession();
  }
}

/** Remove saved data on a confirmed denial, including in other open windows. */
function lockDashboard() {
  if (signingOut) return;
  signingOut = true;
  disconnect();
  energy.stop();
  clearReadings();
  document.body.replaceChildren();
  location.replace("/login");
}

/** Verify QTS before leaving offline mode or continuing a completed day. */
async function checkSession() {
  if (signingOut || document.hidden) return;
  disconnect();
  const current = (controller = new AbortController());
  try {
    const response = await fetch("/auth/qts/status", {
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.any([current.signal, AbortSignal.timeout(8000)]),
    });
    if (current !== controller) return;
    if (response.status === 401 || response.status === 403)
      return lockDashboard();
    if (!response.ok) return showSaved();
    const result = await response.json();
    if (current !== controller) return;
    if (result.authenticated !== true) return lockDashboard();
    if (offline) {
      offline = false;
      void refresh(true);
    } else {
      void energy.update(day.value, false);
      timer = setTimeout(checkSession, 15000);
    }
  } catch {
    if (current === controller) showSaved();
  }
}

/** Load a preset range or the selected date. @param {Element | null} button Null for a calendar day. */
function selectRange(button) {
  hours = button ? parseInt(button.textContent ?? "24", 10) : 24;
  $(".calendar").classList.toggle("active", !button);
  if (button) day.value = "";
  for (const other of document.querySelectorAll(".ranges button"))
    other.setAttribute("aria-pressed", String(other === button));
  chart.update(null, hours);
  $("#empty").hidden = false;
  $("#empty").textContent = t.loading;
  refresh();
}
for (const button of document.querySelectorAll(".ranges button")) {
  button.addEventListener("click", () => selectRange(button));
}
/** Restore the first preset when the date field is cleared. */
day.onchange = () => {
  if (day.validity.valid) selectRange(day.value ? null : $(".ranges button"));
};
/** Open the native picker, exposing its input if showPicker is unavailable. */
$(".calendar").onclick = () => {
  try {
    day.showPicker();
  } catch {
    // Older browsers can still open the native input directly.
    day.classList.add("fallback");
    day.focus();
  }
};
/** Hide the fallback input after date selection. */
day.onblur = () => day.classList.remove("fallback");

/** Restore the current view once after changing the display language. */
$("#language").addEventListener(
  "change",
  () => {
    history.replaceState({ date: day.value, hours }, "");
  },
  { capture: true },
);
const saved = history.state;
if (saved?.hours) {
  history.replaceState(null, "");
  day.value = saved.date;
  const preset = Array.from(document.querySelectorAll(".ranges button")).find(
    (button) => button.textContent === saved.hours + "h",
  );
  selectRange(day.value ? null : (preset ?? $(".ranges button")));
} else refresh();
/** Close the stream in the background and refresh before revealing data. */
document.addEventListener("visibilitychange", () => {
  if (signingOut) return;
  if (document.hidden) {
    disconnect();
    document.body.hidden = true;
  } else {
    restoreTheme();
    if (offline) {
      showSaved();
      void checkSession();
    } else refresh();
  }
});

/** Hide readings before the browser caches the page. */
window.addEventListener("pagehide", () => {
  disconnect();
  document.body.hidden = true;
});
/** Revalidate a restored page before displaying its readings. */
window.addEventListener("pageshow", (event) => {
  if (event.persisted) void (offline ? checkSession() : refresh());
});
window.addEventListener("offline", showSaved);
window.addEventListener("online", () => {
  if (offline) void checkSession();
});
window.addEventListener("storage", (event) => {
  if (readingsCleared(event)) lockDashboard();
});
