import { heatIntensity, heatLimit } from "./heatmap.js";
import { t } from "./language.js";

/** @typedef {Record<string, import("./energy.js").Total>} Totals */
const money = new Intl.NumberFormat(t.locale, {
  style: "currency",
  currency: "EUR",
});
const kg = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 2 });
const delta = new Intl.NumberFormat(t.locale, {
  style: "percent",
  maximumFractionDigits: 1,
  signDisplay: "exceptZero",
});
const kwh = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 2 });
const month = new Intl.DateTimeFormat(t.locale, {
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});
const short = new Intl.DateTimeFormat(t.locale, {
  month: "short",
  timeZone: "UTC",
});
const date = new Intl.DateTimeFormat(t.locale, {
  dateStyle: "medium",
  timeZone: "UTC",
});

/** Get a required element in the insights panel. @param {string} id */
function element(id) {
  return /** @type {HTMLElement} */ (document.getElementById(id));
}

/** Compare calendar months, matching completed days for a month in progress.
 * @param {Totals} rows
 * @param {string} key Selected calendar month (YYYY-MM).
 * @param {string} today Today's Madrid date.
 * @param {1 | 12} offset Months back to compare.
 */
export function compare(rows, key, today, offset) {
  const prior = new Date(key + "-01");
  prior.setUTCMonth(prior.getUTCMonth() + 1 - offset, 0);
  const previous = prior.toISOString().slice(0, 7);
  const current = key === today.slice(0, 7);
  const n = Math.min(Number(today.slice(8)) - 1, prior.getUTCDate());
  let a = rows[key]?.kwh,
    b = rows[previous]?.kwh;
  let valid = !!(rows[key]?.covered && rows[previous]?.covered);
  if (current) {
    a = b = 0;
    valid = n > 0;
    for (let i = 1; i <= n; i++) {
      const suffix = "-" + String(i).padStart(2, "0");
      const left = rows[key + suffix],
        right = rows[previous + suffix];
      if (!left?.covered || !right?.covered) {
        valid = false;
        break;
      }
      a += left.kwh;
      b += right.kwh;
    }
  }
  const dates =
    month.format(new Date(key + "-01")) + " / " + month.format(prior);
  const scope = current && n ? " · " + t.matched.replace("{n}", String(n)) : "";
  return {
    change: valid && b > 0 ? delta.format((a - b) / b) : "—",
    label: dates + scope,
    values: valid
      ? kwh.format(a) + " / " + kwh.format(b) + " kWh"
      : t.noComparison,
  };
}

/** Bind local rates, comparison metrics and a year picker to the existing chart.
 * @param {(iso:string)=>void} select
 * @param {(total:import("./energy.js").Total)=>string} amount
 */
export function createInsights(select, amount) {
  const year = /** @type {HTMLSelectElement} */ (element("energy-year"));
  const best = /** @type {HTMLButtonElement} */ (element("best-day"));
  const price = /** @type {HTMLInputElement} */ (element("price"));
  const carbon = /** @type {HTMLInputElement} */ (element("carbon"));
  /** @type {Totals} */
  let rows = {};
  let selected = "";
  let limit = 0;
  /** Calculate the financial and carbon estimates without sending rates to the server. */
  function impacts() {
    document.querySelectorAll(".impacts").forEach((panel, index) => {
      const row = rows[selected.slice(0, [10, 7, 4][index])];
      panel.replaceChildren();
      if (row?.covered) {
        for (const field of [price, carbon]) {
          if (!field.validity.valid || !Number.isFinite(field.valueAsNumber))
            continue;
          const value = field.valueAsNumber * row.kwh;
          const line = document.createElement("div");
          const output = document.createElement("b");
          output.textContent =
            field === price
              ? money.format(value)
              : kg.format(value / 1000) + " kg";
          line.append(field === price ? t.saved : t.avoided, output);
          panel.append(line);
        }
      }
      panel.toggleAttribute("hidden", !panel.childElementCount);
    });
  }
  for (const field of [price, carbon]) {
    const key = "solarview." + field.id;
    field.value = localStorage.getItem(key) ?? field.defaultValue;
    field.oninput = () => {
      if (field.validity.valid) localStorage.setItem(key, field.value);
      impacts();
    };
  }
  /** Remove custom rates so future default updates also apply to this browser. */
  element("reset-rates").onclick = () => {
    for (const field of [price, carbon]) {
      localStorage.removeItem("solarview." + field.id);
      field.value = field.defaultValue;
    }
    impacts();
  };
  /** Show totals for the chosen year. Retain the focused cell during live refreshes. */
  function annual() {
    const y = year.value;
    const keys = Object.keys(rows).filter(
      (k) => k.startsWith(y) && rows[k].covered,
    );
    const months = keys.filter((k) => k.length === 7);
    const days = keys.filter((k) => k.length === 10);
    const peak = days.reduce(
      (a, b) => (!a || rows[b].kwh > rows[a].kwh ? b : a),
      "",
    );
    const sum = rows[y];
    element("monthly-mean").textContent = months.length
      ? amount({ ...sum, kwh: sum.kwh / months.length })
      : "—";
    element("monthly-label").textContent =
      t.monthsCount + " · " + months.length;
    best.textContent = peak ? amount(rows[peak]) : "—";
    best.disabled = !peak;
    best.onclick = () => select(peak);
    element("best-label").textContent = peak
      ? date.format(new Date(peak))
      : t.none;
    const map = element("heatmap");
    const focused = map.contains(document.activeElement)
      ? document.activeElement?.id
      : "";
    const heading = document.createElement("div");
    heading.setAttribute("aria-hidden", "true");
    heading.append(document.createElement("span"));
    for (let day = 1; day <= 31; day++) {
      const number = document.createElement("span");
      number.textContent = String(day);
      heading.append(number);
    }
    map.replaceChildren(heading);
    for (let m = 1; m <= 12; m++) {
      const key = y + "-" + String(m).padStart(2, "0");
      const line = document.createElement("div");
      const label = document.createElement("span");
      label.textContent = short.format(new Date(key + "-01"));
      line.append(label);
      const last = new Date(Date.UTC(Number(y), m, 0)).getUTCDate();
      for (let i = 1; i <= last; i++) {
        const iso = key + "-" + String(i).padStart(2, "0");
        const row = rows[iso];
        const tile = document.createElement("button");
        tile.className = "tile";
        tile.id = "day-" + iso;
        tile.disabled = !row?.covered;
        tile.title =
          date.format(new Date(iso)) +
          " · " +
          (tile.disabled ? t.none : amount(row));
        tile.setAttribute("aria-label", tile.title);
        if (iso === selected) tile.setAttribute("aria-current", "date");
        if (!tile.disabled) {
          if (row.kwh === 0) tile.classList.add("zero");
          else {
            tile.classList.add("generated");
            tile.style.setProperty(
              "--intensity",
              heatIntensity(row.kwh, limit) * 100 + "%",
            );
          }
        }
        tile.onclick = () => select(iso);
        line.append(tile);
      }
      map.append(line);
    }
    if (focused)
      document.getElementById(focused)?.focus({ preventScroll: true });
  }
  year.onchange = annual;
  /** Update the analysis after loading history or choosing a date.
   * @param {Totals} data @param {string} iso @param {string} today
   */
  return function update(data, iso, today) {
    if (rows !== data) {
      limit = heatLimit(data, today);
      element("heat-scale").hidden = !limit;
      element("heat-limit").textContent = kwh.format(limit) + " kWh+";
    }
    rows = data;
    const key = iso.slice(0, 7);
    const days = Object.keys(rows).filter(
      (k) => k.length === 10 && k.startsWith(key) && rows[k].covered,
    );
    element("daily-mean").textContent = days.length
      ? amount({ ...rows[key], kwh: rows[key].kwh / days.length })
      : "—";
    element("daily-label").textContent =
      month.format(new Date(iso)) + " · " + t.daysCount + " · " + days.length;
    const previous = compare(rows, key, today, 1);
    const annualChange = compare(rows, key, today, 12);
    element("change").textContent = previous.change;
    element("baseline").textContent = previous.label;
    element("previous-values").textContent = previous.values;
    element("year-change").textContent = annualChange.change;
    element("year-baseline").textContent = annualChange.label;
    element("year-values").textContent = annualChange.values;
    const years = Array.from(
      new Set([
        iso.slice(0, 4),
        ...Object.keys(rows).filter((k) => k.length === 4),
      ]),
    )
      .sort()
      .reverse();
    const target =
      selected === iso && years.includes(year.value)
        ? year.value
        : iso.slice(0, 4);
    year.replaceChildren(...years.map((y) => new Option(y, y)));
    year.value = target;
    selected = iso;
    impacts();
    annual();
  };
}
