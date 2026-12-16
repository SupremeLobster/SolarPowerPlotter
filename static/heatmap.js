/** Find the shared upper bound in kWh using all retained years.
 * @param {Record<string, import("./energy.js").Total>} rows
 * @param {string} today Latest Madrid date in the snapshot.
 */
export function heatLimit(rows, today) {
  const values = [];
  let observed = 0;
  for (const [iso, row] of Object.entries(rows)) {
    if (iso.length !== 10 || !row.covered) continue;
    observed = Math.max(observed, row.kwh);
    // Elapsed time accounts for both 23-hour and 25-hour Madrid days.
    if (iso < today && row.elapsed > 0 && row.covered / row.elapsed >= 0.95)
      values.push(row.kwh);
  }
  values.sort((a, b) => a - b);
  const rank = Math.ceil(0.95 * values.length);
  // For fewer than 20 days the nearest rank is already the maximum.
  // A zero percentile needs a positive scale if any generation was recorded.
  return values[rank - 1] || values.at(-1) || observed;
}

/** Map positive production to an OKLCH mixing fraction, clamping outliers.
 * @param {number} kwh
 * @param {number} limit
 */
export function heatIntensity(kwh, limit) {
  return limit > 0 ? Math.min(kwh / limit, 1) ** 0.8 : 0;
}
