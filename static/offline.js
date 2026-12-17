/** @typedef {import("./chart.js").ChartData} ChartData */
const prefix = "solarview.snapshot.";
const datesKey = prefix + "dates";
const presets = ["hours=1", "hours=6", "hours=12", "hours=24"];

/** Store only the rendered dashboard and its versioned assets, never login or API responses. */
export async function prepareShell() {
  if (!("caches" in window) || !("serviceWorker" in navigator)) return;
  const cache = await caches.open("solarview-shell-v2");
  const base = new URL(".", import.meta.url);
  const marker = base.href + document.documentElement.lang;
  if (await cache.match(marker)) return;
  const response = await fetch("/", { cache: "no-store", redirect: "error" });
  if (
    !response.ok ||
    !(await response.clone().text()).includes(base.pathname + "dashboard.js")
  )
    return;
  const assets = [
    "dashboard.css",
    "language.css",
    "solar.svg",
    "dashboard.js",
    "analytics.js",
    "plots.js",
    "periods.js",
    "language.js",
    "install.js",
    "chart.js",
    "energy.js",
    "insights.js",
    "heatmap.js",
    "live.js",
    "offline.js",
  ].map((name) => new URL(name, base).href);
  await cache.addAll(assets);
  await cache.put("/", response);
  await cache.put(marker, new Response(""));
  for (const request of await cache.keys()) {
    if (
      request.url !== marker &&
      !assets.includes(request.url) &&
      new URL(request.url).pathname !== "/"
    )
      await cache.delete(request);
  }
}

/** Read a bounded snapshot. Missing or unavailable storage must not block live data.
 * @template T
 * @param {string} key
 * @param {T} fallback
 * @returns {T}
 */
function read(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem(key) || "null") ?? fallback;
  } catch {
    return fallback;
  }
}

/** @param {string} key @param {unknown} value */
function save(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {}
}

/** @returns {Record<string, ChartData>} Combine saved ranges only when browsing offline. */
export function charts() {
  /** @type {Record<string, ChartData>} */
  const saved = read(datesKey, {});
  for (const query of presets) {
    const data = read(prefix + query, null);
    if (data) saved[query] = data;
  }
  return saved;
}

/** Replace just the active rolling range, or retain the seven most recently viewed dates.
 * @param {string} query @param {ChartData} data
 */
export function saveChart(query, data) {
  if (presets.includes(query)) {
    save(prefix + query, data);
  } else if (/^date=\d{4}-\d{2}-\d{2}$/.test(query)) {
    /** @type {Record<string, ChartData>} */
    const prior = read(datesKey, {});
    delete prior[query];
    const next = { [query]: data, ...prior };
    save(datesKey, Object.fromEntries(Object.entries(next).slice(0, 7)));
  }
}

/** Detect a sign-out in another window. @param {StorageEvent} event */
export function readingsCleared(event) {
  return (
    event.newValue === null && (!event.key || event.key.startsWith(prefix))
  );
}

const energyKey = prefix + "energy";
/** @returns {Record<string, import("./energy.js").Total>} */
export function cachedEnergy() {
  return read(energyKey, {});
}
/** Replace the whole summary as the server retention window advances.
 * @param {Record<string, import("./energy.js").Total>} rows
 */
export function saveEnergy(rows) {
  save(energyKey, rows);
}

/** Discard readings but keep display preferences and the empty UI. */
export function clearReadings() {
  for (const key of [
    energyKey,
    pairKey,
    datesKey,
    ...presets.map((query) => prefix + query),
  ])
    localStorage.removeItem(key);
}

/** @typedef {{selected:(number|null)[], reference:(number|null)[]}} Pair */
const pairKey = prefix + "pairs";
/** @returns {Record<string,Pair>} */
function pairs() {
  return read(pairKey, {});
}
/** @param {string} query @returns {Pair | undefined} */
export function savedPair(query) {
  return pairs()[query];
}
/** Retain the last seven comparisons for offline use.
 * @param {string} query @param {Pair} data
 */
export function savePair(query, data) {
  const recent = pairs();
  delete recent[query];
  save(
    pairKey,
    Object.fromEntries(
      Object.entries({ [query]: data, ...recent }).slice(0, 7),
    ),
  );
}
