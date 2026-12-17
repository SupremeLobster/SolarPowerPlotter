/** @typedef {Record<string, import("./energy.js").Total>} Totals */

/** Shift a Madrid calendar date without involving the browser's timezone.
 * @param {string} iso @param {number} offset
 */
export function shiftDay(iso, offset) {
  const date = new Date(iso);
  date.setUTCDate(date.getUTCDate() + offset);
  return date.toISOString().slice(0, 10);
}

/** Match February 29 to the last available February day.
 * @param {string} iso
 */
export function lastYear(iso) {
  const prior = Number(iso.slice(0, 4)) - 1;
  return prior + (iso.endsWith("-02-29") ? "-02-28" : iso.slice(4));
}

/** Sum observed generation in a trailing calendar window including today.
 * @param {Totals} rows @param {string} today @param {number} length
 */
export function rolling(rows, today, length) {
  let kwh = 0,
    days = 0;
  for (let i = 0; i < length; i++) {
    const row = rows[shiftDay(today, -i)];
    if (row?.covered) {
      kwh += row.kwh;
      days++;
    }
  }
  return { kwh, days };
}

/** Build chronological monthly series, keeping unobserved periods distinct from zero.
 * @param {Totals} rows @param {string} today
 */
export function annualSeries(rows, today) {
  const years = Object.keys(rows)
    .filter((key) => key.length === 4 && rows[key].covered)
    .sort()
    .reverse();
  const dates = Object.keys(rows).filter(
    (key) => key.length === 10 && key < today && rows[key].covered,
  );
  const series = years.map((year) => {
    let total = 0,
      matched = 0,
      previous = 0,
      days = 0;
    const monthly = Array.from({ length: 12 }, (_, i) => {
      const row = rows[year + "-" + String(i + 1).padStart(2, "0")];
      return row?.covered ? row.kwh : null;
    });
    const cumulative = monthly.map((value) =>
      value === null ? null : (total += value),
    );
    for (const date of dates) {
      if (!date.startsWith(year) || date.endsWith("-02-29")) continue;
      const prior = rows[lastYear(date)];
      if (!prior?.covered) continue;
      matched += rows[date].kwh;
      previous += prior.kwh;
      days++;
    }
    return {
      year,
      monthly,
      cumulative,
      total,
      days,
      change: previous > 0 ? matched / previous - 1 : null,
    };
  });
  const means = Array.from({ length: 12 }, (_, i) => {
    const values = series
      .map((item) => item.monthly[i])
      .filter((v) => v !== null);
    return values.length
      ? values.reduce((a, b) => a + b, 0) / values.length
      : null;
  });
  return { series, means };
}
