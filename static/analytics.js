import { t } from "./language.js";
import { annualSeries, lastYear, rolling, shiftDay } from "./periods.js";
import { plot } from "./plots.js";
import { savedPair, savePair } from "./offline.js";

/** @typedef {Record<string, import("./energy.js").Total>} Totals */
/** @param {string} id */
const el = (id) => /** @type {HTMLElement} */ (document.getElementById(id));
const number = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 1 });
const percent = new Intl.NumberFormat(t.locale, {
  style: "percent",
  signDisplay: "exceptZero",
  maximumFractionDigits: 1,
});
const month = new Intl.DateTimeFormat(t.locale, {
  month: "short",
  timeZone: "UTC",
});
const date = new Intl.DateTimeFormat(t.locale, {
  dateStyle: "medium",
  timeZone: "UTC",
});
const months = Array.from({ length: 12 }, (_, i) =>
  month.format(Date.UTC(2024, i, 1)),
);
const quarters = Array.from(
  { length: 96 },
  (_, i) =>
    String(Math.floor(i / 4)).padStart(2, "0") +
    ":" +
    String((i % 4) * 15).padStart(2, "0"),
);

/** Connect view switching, retained summaries and on-demand power comparisons.
 * @param {()=>void} lock
 */
export function createAnalytics(lock) {
  const view = el("analytics"),
    tab = el("analytics-tab"),
    overview = el("overview-tab");
  const base = /** @type {HTMLInputElement} */ (el("curve-day"));
  const other = /** @type {HTMLInputElement} */ (el("curve-other"));
  const mode = /** @type {HTMLSelectElement} */ (el("curve-mode"));
  const bars = plot("monthly-bars", t.monthlyBars, months, "kWh");
  const lines = plot("annual-lines", t.cumulative, months, "kWh");
  const curves = plot("power-lines", t.curves, quarters, "W");
  let today = "",
    offline = false;
  /** @type {Totals} */
  let rows = {};
  /** @type {AbortController | undefined} */
  let request;
  let displayed = "";
  /** Stop pending reads when changing views, logging out or losing connectivity. */
  function stop() {
    request?.abort();
    request = undefined;
  }
  /** Fetch only the requested pair, ignoring stale or cancelled responses. */
  async function load() {
    stop();
    if (view.hidden || document.hidden) return;
    const status = el("curve-status");
    const selected = base.value;
    el("custom-day").hidden = mode.value !== "custom";
    const panel = el("power-lines");
    /** Hide previous dates whenever a new selection cannot be shown. */
    function unavailable(message = t.noComparison) {
      displayed = "";
      panel.hidden = true;
      status.hidden = false;
      status.textContent = message;
    }
    if (
      !base.validity.valid ||
      (mode.value === "custom" && !other.validity.valid)
    )
      return unavailable();
    const ref =
      mode.value === "previous"
        ? shiftDay(selected, -1)
        : mode.value === "year"
          ? lastYear(selected)
          : mode.value === "custom"
            ? other.value
            : "average";
    if (ref !== "average" && ref < base.min) return unavailable();
    const query = new URLSearchParams({
      date: selected,
      reference: ref,
    }).toString();
    if (displayed === query && selected < today && ref !== today && !offline)
      return;
    if (displayed !== query) unavailable(t.loading);
    let data = offline ? savedPair(query) : undefined;
    if (!offline) {
      const current = (request = new AbortController());
      try {
        const response = await fetch("/api/compare?" + query, {
          cache: "no-store",
          signal: AbortSignal.any([current.signal, AbortSignal.timeout(30000)]),
        });
        if (current !== request) return;
        if (response.status === 401 || response.status === 403) return lock();
        if (!response.ok) throw Error();
        data = await response.json();
        if (current !== request || !view.isConnected || !data) return;
        savePair(query, data);
      } catch {
        if (current === request) unavailable(t.energyError);
        return;
      }
    }
    if (!data) return unavailable(t.uncached);
    displayed = query;
    const available =
      data.selected.some((v) => v !== null) &&
      data.reference.some((v) => v !== null);
    status.textContent = t.noComparison;
    status.hidden = available;
    panel.hidden = false;
    const noon = data.selected
      .slice(0, 49)
      .map((v) => v !== null)
      .lastIndexOf(true);
    curves(
      [
        { label: date.format(new Date(selected)), values: data.selected },
        {
          label: ref === "average" ? t.monthCurve : date.format(new Date(ref)),
          values: data.reference,
        },
      ],
      noon < 0 ? 48 : noon,
    );
  }
  /** Render energy comparisons from the same snapshot used by the dashboard. */
  function render() {
    if (view.hidden) return;
    for (const n of [30, 365]) {
      const sum = rolling(rows, today, n);
      el("rolling-" + n).textContent = sum.days
        ? number.format(sum.kwh) + " kWh"
        : "—";
      el("days-" + n).textContent = t.daysCount + " · " + sum.days + "/" + n;
    }
    const { series, means } = annualSeries(rows, today);
    const index = Number(today.slice(5, 7)) - 1;
    bars(
      [
        ...series.map((item) => ({
          label: item.year,
          values: item.monthly,
          bars: true,
        })),
        { label: t.meanMonth, values: means, dashed: true },
      ],
      index,
    );
    lines(
      series.map((item) => ({ label: item.year, values: item.cumulative })),
      index,
    );
    el("year-table").replaceChildren(
      ...series.map((item) => {
        const row = document.createElement("tr");
        for (const value of [
          item.year,
          number.format(item.total),
          item.change === null ? "—" : percent.format(item.change),
          String(item.days),
        ]) {
          const cell = document.createElement("td");
          cell.textContent = value;
          row.append(cell);
        }
        return row;
      }),
    );
    void load();
  }
  /** @param {boolean} active */
  function open(active) {
    view.hidden = !active;
    el("overview").hidden = active;
    tab.setAttribute("aria-pressed", String(active));
    overview.setAttribute("aria-pressed", String(!active));
    if (active) render();
    else stop();
  }
  tab.onclick = () => open(true);
  overview.onclick = () => open(false);
  base.onchange = other.onchange = mode.onchange = load;
  /** @param {Totals} data @param {string} current @param {boolean} saved */
  function update(data, current, saved) {
    if (rows === data && offline === saved) return;
    if (offline !== saved || today !== current) displayed = "";
    rows = data;
    offline = saved;
    if (!base.value || base.value === today) base.value = current;
    today = current;
    const minimum =
      Object.keys(rows)
        .filter((k) => k.length === 10)
        .sort()[0] ?? today;
    base.min = other.min = minimum;
    base.max = other.max = today;
    if (!other.value) other.value = shiftDay(today, -1);
    tab.removeAttribute("disabled");
    render();
  }
  return { update, stop };
}
