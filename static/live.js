/** @typedef {import("./chart.js").ChartData} ChartData */
/** @typedef {ChartData & {remove?: number[]}} Frame */

/**
 * Merge chart changes by timestamp. Each new connection starts with a full snapshot.
 * @param {string} query Selected hours or Madrid date.
 * @param {AbortSignal} signal Cancels the stream when the view changes.
 * @param {(chart:ChartData)=>void} display
 * @param {()=>void} lock Clear private content when access cannot be verified.
 */
export function subscribe(query, signal, display, lock) {
  const source = new EventSource("/api/live?" + query);
  /** @type {Map<number,number>} */
  const points = new Map();
  // Bound silent connections, including proxies that buffer the event stream.
  let watchdog = setTimeout(lock, 30000);
  signal.addEventListener(
    "abort",
    () => {
      source.close();
      clearTimeout(watchdog);
    },
    { once: true },
  );
  source.addEventListener("expired", () => {
    if (!signal.aborted) lock();
  });
  source.onerror = () => {
    if (signal.aborted) return;
    document.body.hidden = true;
    if (source.readyState === EventSource.CLOSED) lock();
    // EventSource retries transient failures. The watchdog stays armed until data arrives.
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
    watchdog = setTimeout(lock, 30000);
    display(frame);
  };
}
