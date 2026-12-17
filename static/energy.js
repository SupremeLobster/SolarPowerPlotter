import { createAnalytics } from "./analytics.js";
import { cachedEnergy, saveEnergy } from "./offline.js";
import { compare, createInsights } from "./insights.js";
import { t } from "./language.js";

/** @typedef {{kwh:number,covered:number,elapsed:number}} Total */
const quantity = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 3 });
const percent = new Intl.NumberFormat(t.locale, {
  style: "percent",
  maximumFractionDigits: 1,
});
const dayLabel = new Intl.DateTimeFormat(t.locale, {
  dateStyle: "medium",
  timeZone: "UTC",
});
const monthLabel = new Intl.DateTimeFormat(t.locale, {
  month: "long",
  year: "numeric",
  timeZone: "UTC",
});

/** Distinguish an observed zero from an unmeasured period. @param {Total} sum */
function amount(sum) {
  if (!sum.covered) return "—";
  return (
    (sum.kwh > 0 && sum.kwh < 0.001
      ? "< " + quantity.format(0.001)
      : quantity.format(sum.kwh)) + " kWh"
  );
}

/** Connect the retained calendar to the power chart.
 * @param {(date:string)=>void} select
 * @param {()=>void} lock
 */
export function createEnergy(select, lock) {
  const analytics = createAnalytics(lock);
  const totals = /** @type {HTMLElement} */ (
    document.querySelector("#energy-totals")
  );
  const status = /** @type {HTMLElement} */ (
    document.querySelector("#energy-status")
  );
  const history = /** @type {HTMLDetailsElement} */ (
    document.querySelector("#energy-history")
  );
  const months = /** @type {HTMLElement} */ (document.querySelector("#months"));
  /** @type {Record<string, Total>} */
  let rows = {};
  const insights = /** @type {HTMLElement} */ (
    document.querySelector("#insights")
  );
  const updateInsights = createInsights(select, amount);
  let today = "";
  let selected = "";
  let updated = 0;
  /** @type {AbortController | null} */
  let loading = null;

  /** Group available history by calendar month, retaining expanded rows on refresh. */
  function breakdown() {
    const keys = Object.keys(rows).sort().reverse();
    const entries = keys.filter((key) => key.length === 7 && rows[key].covered);
    history.hidden = !entries.length;
    if (!history.open) return;
    const expanded = new Set(
      Array.from(months.querySelectorAll("details[open]"), (el) => el.id),
    );
    const peak = Math.max(0, ...entries.map((key) => rows[key].kwh));
    months.replaceChildren();
    for (const key of entries) {
      const group = document.createElement("details");
      group.id = "energy-" + key;
      group.open = expanded.has(group.id);
      const heading = document.createElement("summary");
      const sum = rows[key];
      const bar = document.createElement("progress");
      bar.max = peak || 1;
      bar.value = sum.kwh;
      bar.setAttribute("aria-hidden", "true");
      const value = document.createElement("strong");
      value.textContent = amount(sum);
      heading.append(monthLabel.format(new Date(key + "-01")), bar, value);
      group.append(heading);
      function fillDays() {
        if (!group.open || group.childElementCount > 1) return;
        const annual = compare(rows, key, today, 12);
        const summary = document.createElement("p");
        summary.className = "month-comparison";
        const change = document.createElement("strong");
        change.textContent = annual.change;
        summary.append(
          annual.label,
          document.createElement("br"),
          annual.values,
          change,
        );
        group.append(summary);
        for (const iso of keys.filter(
          (k) => k.length === 10 && k.startsWith(key),
        )) {
          const row = rows[iso];
          const button = document.createElement("button");
          button.disabled = !row.covered;
          button.title = button.disabled ? t.noEnergy : t.viewDay;
          const label = document.createElement("span");
          label.textContent = dayLabel.format(new Date(iso));
          button.append(label, amount(row));
          button.onclick = () => select(iso);
          group.append(button);
        }
      }
      group.ontoggle = fillDays;
      fillDays();
      months.append(group);
    }
  }
  history.ontoggle = breakdown;

  /** Show the selected day and the calendar month and year containing it. */
  function render() {
    const date = new Date(selected);
    const labels = [
      dayLabel.format(date),
      monthLabel.format(date),
      selected.slice(0, 4),
    ];
    totals.querySelectorAll(".period").forEach((card, i) => {
      const prefix = selected.slice(0, [10, 7, 4][i]);
      const sum = rows[prefix] ?? { kwh: 0, covered: 0, elapsed: 0 };
      const ratio = sum.covered / (sum.elapsed || 1);
      const [period, time, value, bar, coverage] = Array.from(card.children);
      time.textContent = labels[i];
      value.textContent = amount(sum);
      bar.setAttribute("value", String(ratio));
      bar.setAttribute("aria-label", period.textContent + " · " + t.coverage);
      coverage.textContent = sum.covered
        ? t.coverage + " " + percent.format(ratio)
        : t.noEnergy;
    });
    updateInsights(rows, selected, today);
    insights.hidden = totals.hidden = false;
    status.hidden = true;
  }

  /** Render the complete summary from either source. */
  function showRows(offline = false) {
    today =
      Object.keys(rows)
        .filter((k) => k.length === 10)
        .sort()
        .at(-1) ?? selected;
    render();
    breakdown();
    analytics.update(rows, today, offline);
  }
  /** Refresh about once a minute while the dashboard is visible, independently of chart requests.
   * @param {string} date Madrid calendar date.
   * @param {boolean} offline Use saved totals without a request.
   */
  async function update(date, offline) {
    if (offline) {
      analytics.stop();
      loading?.abort();
      loading = null;
      updated = 0;
      selected = date;
      if (!today) rows = cachedEnergy();
      if (Object.keys(rows).length) showRows(true);
      else {
        totals.hidden = insights.hidden = history.hidden = true;
        status.hidden = false;
        status.textContent = t.uncached;
      }
      return;
    }
    if (date !== selected) {
      selected = date;
      if (today) render();
      else {
        updated = 0;
        totals.hidden = true;
        status.hidden = false;
        status.textContent = t.loading;
      }
    }
    if (loading || Date.now() - updated < 60000) return;
    const request = (loading = new AbortController());
    try {
      const response = await fetch("/api/energy", {
        cache: "no-store",
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(60000)]),
      });
      if (request !== loading || !totals.isConnected) return;
      if (response.status === 401 || response.status === 403) {
        lock();
        return;
      }
      if (!response.ok) throw Error(String(response.status));
      const data = await response.json();
      if (request !== loading || !totals.isConnected) return;
      rows = data;
      saveEnergy(rows);
      showRows();
    } catch {
      if (request !== loading || !totals.isConnected) return;
      rows = {};
      today = "";
      status.hidden = false;
      status.textContent = t.energyError;
      insights.hidden = totals.hidden = history.hidden = true;
    } finally {
      if (request === loading) {
        updated = Date.now();
        loading = null;
      }
    }
  }
  return { update, stop: analytics.stop };
}
