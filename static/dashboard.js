const $ = (selector) => document.querySelector(selector);
const canvas = $("canvas");
const ctx = canvas.getContext("2d");
const day = $("#day");
const tooltip = $("output");
const format = (value) => value.toLocaleString("en-US");
const madrid = (options) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Madrid", ...options });
const tick = madrid({ hour: "2-digit", minute: "2-digit" });
const clock = madrid({ timeStyle: "medium" });
const date = madrid({ dateStyle: "medium" });
let hours = 1,
  data,
  selected,
  timer,
  controller;

function applyTheme(dark) {
  document.documentElement.classList.toggle("dark", dark);
  $('meta[name="theme-color"]').content = dark ? "#101821" : "#f6f7f8";
  $("#theme").setAttribute("aria-pressed", dark);
  draw();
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
  draw();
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
  selected = null;
  data = null;
  draw();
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

function draw() {
  const w = canvas.clientWidth,
    h = canvas.clientHeight;
  const scale = window.devicePixelRatio || 1;
  canvas.width = w * scale;
  canvas.height = h * scale;
  ctx.scale(scale, scale);
  tooltip.hidden = true;
  if (!data?.points.length) return;
  const { start, end, points } = data;
  const style = getComputedStyle(canvas);
  const color = (key) => style.getPropertyValue("--" + key).trim();
  const left = 60,
    right = w - 19,
    bottom = h - 32,
    top = 16;
  const peak = Math.max(4, ...points.map((p) => p[1]));
  const unit = 10 ** Math.floor(Math.log10(peak / 4));
  const step = Math.ceil(peak / 4 / unit) * unit;
  const x = (t) => left + ((t - start) / (end - start)) * (right - left);
  const y = (v) => bottom - (v / (4 * step)) * (bottom - top);
  ctx.font = "12px system-ui";
  ctx.textBaseline = "middle";
  ctx.textAlign = "right";
  ctx.fillStyle = color("muted");
  ctx.strokeStyle = color("border");
  for (let i = 0; i <= 4; i++) {
    const py = y(step * i);
    ctx.fillText(format(step * i) + " W", left - 11, py);
    ctx.beginPath();
    ctx.moveTo(left, py);
    ctx.lineTo(right, py);
    ctx.stroke();
  }
  ctx.textAlign = "center";
  const ticks = w < 480 ? 3 : w < 800 ? 6 : hours === 1 ? 10 : 12;
  for (let i = 0; i <= ticks; i++) {
    const time = start + ((end - start) * i) / ticks;
    ctx.fillText(tick.format(time * 1000), x(time), bottom + 22);
  }
  const gradient = ctx.createLinearGradient(0, top, 0, bottom);
  gradient.addColorStop(0, "#ff912a60");
  gradient.addColorStop(1, "#ffad3a06");
  ctx.fillStyle = gradient;
  ctx.strokeStyle = color("accent");
  ctx.lineWidth = 2.4;
  ctx.lineJoin = "round";
  let first = 0;
  // Stop the line across outages instead of inventing production.
  points.forEach(([t, v], i) => {
    if (i === first) ctx.beginPath();
    ctx.lineTo(x(t), y(v));
    if (
      i === points.length - 1 ||
      points[i + 1][0] - t > Math.max(60, hours * 15)
    ) {
      ctx.stroke();
      ctx.lineTo(x(t), bottom);
      ctx.lineTo(x(points[first][0]), bottom);
      ctx.fill();
      first = i + 1;
    }
  });
  const inspecting = selected != null;
  const [t, v] =
    points[Math.min(selected ?? points.length - 1, points.length - 1)];
  if (inspecting) {
    ctx.beginPath();
    ctx.moveTo(x(t), top);
    ctx.lineTo(x(t), bottom);
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.stroke();
    ctx.setLineDash([]);
    tooltip.hidden = false;
    tooltip.textContent = clock.format(t * 1000) + " · " + format(v) + " W";
    tooltip.style.left = Math.max(78, Math.min(w - 78, x(t))) + "px";
    tooltip.style.top = (y(v) < 56 ? y(v) + 16 : y(v) - 50) + "px";
  }
  ctx.beginPath();
  ctx.arc(x(t), y(v), 5.5, 0, Math.PI * 2);
  ctx.fillStyle = color("accent");
  ctx.fill();
  ctx.strokeStyle = color("card");
  ctx.lineWidth = 2;
  ctx.stroke();
}

function inspect(event) {
  if (!data?.points.length) return;
  const bounds = canvas.getBoundingClientRect();
  const fraction = (event.clientX - bounds.left - 60) / (bounds.width - 79);
  const time = data.start + fraction * (data.end - data.start);
  selected = data.points.reduce(
    (best, p, i) =>
      Math.abs(p[0] - time) < Math.abs(data.points[best][0] - time) ? i : best,
    0,
  );
  draw();
}
const chart = $("#chart");
chart.onpointermove = chart.onpointerdown = inspect;
chart.onblur = chart.onpointerleave = (event) => {
  if (event.pointerType !== "touch") {
    selected = null;
    draw();
  }
};
chart.onkeydown = (event) => {
  if (!data?.points.length) return;
  const last = data.points.length - 1;
  if (event.key === "Escape") selected = null;
  else if (event.key === "ArrowLeft")
    selected = Math.max(0, (selected ?? last) - 1);
  else if (event.key === "ArrowRight")
    selected = Math.min(last, (selected ?? -1) + 1);
  else return;
  event.preventDefault();
  draw();
};
new ResizeObserver(draw).observe(chart);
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

if (window.isSecureContext && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch((error) => {
    console.warn("Solarview service worker unavailable", error);
  });

  const standalone =
    matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (!standalone) {
    const install = $("#install");
    const ios =
      /iPhone|iPad|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    $("#ios-install").hidden = !ios;

    window.addEventListener("beforeinstallprompt", (event) => {
      event.preventDefault();
      $("#ios-install").hidden = true;
      install.hidden = false;
      install.onclick = () => {
        install.hidden = true;
        install.onclick = null;
        event.prompt();
      };
    });
    window.addEventListener("appinstalled", () => {
      install.hidden = true;
      install.onclick = null;
    });
  }
}
