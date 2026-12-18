/** @typedef {import("./chart.js").ChartData} ChartData */
/** @typedef {ChartData & {remove?: number[]}} Frame */

/**
 * Merge chart changes by timestamp. Each new connection starts with a full snapshot.
 * @param {string} query Selected hours or Madrid date.
 * @param {AbortSignal} signal Cancels the stream when the view changes.
 * @param {(chart:ChartData)=>void} display
 * @param {()=>void} expired Clear local readings after a confirmed rejection.
 * @param {()=>void} interrupted Recheck the session after an interruption.
 */
export function subscribe(query, signal, display, expired, interrupted) {
  const source = new EventSource("/api/live?" + query);
  /** @type {Map<number,number>} */
  const points = new Map();
  // Bound silent connections, including proxies that buffer the event stream.
  let watchdog = setTimeout(interrupted, 30000);
  signal.addEventListener(
    "abort",
    () => {
      source.close();
      clearTimeout(watchdog);
    },
    { once: true },
  );
  source.addEventListener("expired", () => {
    if (!signal.aborted) expired();
  });
  source.addEventListener("unavailable", () => {
    if (!signal.aborted) interrupted();
  });
  source.onerror = () => {
    if (signal.aborted) return;
    interrupted();
  };
  source.onmessage = (event) => {
    if (signal.aborted) return;
    /** @type {Frame} */
    const frame = JSON.parse(event.data);
    if (!frame.remove) points.clear();
    else for (const timestamp of frame.remove) points.delete(timestamp);
    for (const [timestamp, watts] of frame.points) points.set(timestamp, watts);
    frame.points = Array.from(points).sort((a, b) => a[0] - b[0]);
    clearTimeout(watchdog);
    watchdog = setTimeout(interrupted, 30000);
    display(frame);
  };
}
