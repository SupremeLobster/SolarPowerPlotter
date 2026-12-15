import { createChart } from "./chart.js";
import "./install.js";

const $ = (selector) => document.querySelector(selector);
const day = $("#day");
const format = (value) => value.toLocaleString("en-US");
const madrid = (options) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Madrid", ...options });
const tick = madrid({ hour: "2-digit", minute: "2-digit" });
const clock = madrid({ timeStyle: "medium" });
const date = madrid({ dateStyle: "medium" });
const chart = createChart($("#chart"), { format, clock, tick });
let hours = 1,
  data,
  timer,
  controller;

function applyTheme(dark) {
  document.documentElement.classList.toggle("dark", dark);
  $('meta[name="theme-color"]').content = dark ? "#101821" : "#f6f7f8";
  $("#theme").setAttribute("aria-pressed", dark);
  chart.draw();
}
applyTheme(localStorage.theme === "dark");
$("#theme").onclick = () => {
  const dark = !document.documentElement.classList.contains("dark");
  localStorage.theme = dark ? "dark" : "light";
  applyTheme(dark);
};

function render() {
  const { points, live, end, average, count } = data;
  day.min = data.earliest;
  day.max = data.today;
  const stamp = count ? points.at(-1)[0] * 1000 : 0;
  $("#status").textContent = day.value
    ? "History"
    : live
      ? "Live"
      : count
        ? "Historical data"
        : "Offline";
  $("#status").classList.toggle("live", live);
  $("#label").textContent = day.value
    ? "Last power that day"
    : live || !count
      ? "Current power"
      : "Last recorded power";
  $("#stamp").textContent = count
    ? (live ? "Updated " : date.format(stamp) + " · ") + clock.format(stamp)
    : day.value
      ? day.value
      : "Waiting for the inverter";
  $("#power").textContent = count ? format(points.at(-1)[1]) : "—";
  $("#peak").textContent = count
    ? format(Math.max(...points.map((p) => p[1]))) + " W"
    : "—";
  $("#average").textContent = count ? format(average) + " W" : "—";
  $("#count").textContent = count ? format(count) : "—";
  $("#empty").hidden = !!count;
  $("#empty").textContent = day.value
    ? "No readings for this day"
    : "No readings yet";
  chart.update(data, hours);
}

let signingOut = false;
$("#logout").onclick = async function startLogout() {
  signingOut = true;
  clearTimeout(timer);
  controller?.abort();
  controller = null;
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  status.textContent = "Logging out…";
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
  status.textContent = "Could not confirm logout. Reconnect and retry.";
  const retry = document.createElement("button");
  retry.textContent = "Retry logout";
  retry.id = "logout";
  retry.onclick = startLogout;
  document.body.append(retry);
};

async function refresh() {
  if (signingOut) return;
  clearTimeout(timer);
  controller?.abort();
  const current = (controller = new AbortController());
  const timeout = setTimeout(() => current.abort(), 10000);
  try {
    const query = day.value ? "date=" + day.value : "hours=" + hours;
    $("#download").href = "/api/history?" + query + "&format=csv";
    const response = await fetch("/api/history?" + query, {
      signal: current.signal,
      cache: "no-store",
    });
    if (!response.ok) throw Error(response.status);
    const history = await response.json();
    if (current !== controller) return;
    data = history;
    render();
    document.body.hidden = document.hidden;
  } catch {
    if (current !== controller) return;
    lockDashboard();
  } finally {
    clearTimeout(timeout);
    if (current === controller && !document.hidden)
      timer =
        day.value && data && day.value < data.today
          ? setTimeout(checkSession, 15000)
          : setTimeout(refresh, 5000);
  }
}

function lockDashboard() {
  if (signingOut) return;
  clearTimeout(timer);
  controller?.abort();
  controller = null;
  document.body.replaceChildren();
  location.replace("/login");
}

// Past dates do not need fresh readings, but still need a live QTS session.
async function checkSession() {
  const current = controller;
  try {
    const response = await fetch("/auth/qts/status", {
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok || (await response.json()).authenticated !== true)
      lockDashboard();
  } catch {
    lockDashboard();
  }
  if (current === controller && !document.hidden)
    timer = setTimeout(checkSession, 15000);
}

function selectRange(button) {
  hours = button ? parseInt(button.textContent) : 24;
  $(".calendar").classList.toggle("active", !button);
  if (button) day.value = "";
  for (const other of document.querySelectorAll(".ranges button"))
    other.setAttribute("aria-pressed", other === button);
  data = null;
  chart.update(data, hours);
  $("#empty").hidden = false;
  $("#empty").textContent = "Loading readings…";
  refresh();
}
for (const button of document.querySelectorAll(".ranges button")) {
  button.onclick = () => selectRange(button);
}
day.onchange = () => {
  if (day.validity.valid) selectRange(day.value ? null : $(".ranges button"));
};
$(".calendar").onclick = () => {
  try {
    day.showPicker();
  } catch {
    // Older browsers can still open the native input directly.
    day.classList.add("fallback");
    day.focus();
  }
};
day.onblur = () => day.classList.remove("fallback");

refresh();
document.addEventListener("visibilitychange", () => {
  clearTimeout(timer);
  if (signingOut) return;
  if (document.hidden) document.body.hidden = true;
  else refresh();
});

window.addEventListener("pagehide", () => {
  document.body.hidden = true;
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) refresh();
});
window.addEventListener("offline", lockDashboard);
