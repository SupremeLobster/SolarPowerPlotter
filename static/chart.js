/**
 * A sampled [Unix seconds, watts] pair from the history endpoint.
 * @typedef {[number, number]} Reading
 */

/**
 * @typedef {object} ChartData
 * @property {number} start Lower bound in Unix seconds.
 * @property {number} end Upper bound in Unix seconds.
 * @property {Reading[]} points Chronological samples preserving peaks and troughs.
 * @property {boolean} live Whether the latest reading is current.
 * @property {string} today Latest selectable local date (YYYY-MM-DD).
 * @property {string} earliest Earliest selectable local date (YYYY-MM-DD).
 * @property {number} [average] Mean watts across all readings in a nonempty range.
 * @property {number} [count] Number of readings before sampling, omitted for empty ranges.
 */

/**
 * Bind a responsive power chart to its canvas, tooltip and input handlers.
 * @param {HTMLElement} chart
 * @param {{format: (watts: number) => string, clock: Intl.DateTimeFormat, tick: Intl.DateTimeFormat}} options
 */
export function createChart(chart, { format, clock, tick }) {
  const canvas = /** @type {HTMLCanvasElement} */ (
    chart.querySelector("canvas")
  );
  const ctx = /** @type {CanvasRenderingContext2D} */ (canvas.getContext("2d"));
  const tooltip = /** @type {HTMLOutputElement} */ (
    chart.querySelector("output")
  );
  /** @type {ChartData | null} */
  let data = null;
  let hours = 1;
  /** @type {number | null} Index being inspected, or null to follow the latest reading. */
  let selected = null;

  /** Redraw at device resolution, leaving gaps where readings are missing. */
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
    /** @param {string} key Theme variable without its CSS prefix. */
    const color = (key) => style.getPropertyValue("--" + key).trim();
    const left = 60,
      right = w - 19,
      bottom = h - 32,
      top = 16;
    const peak = Math.max(4, ...points.map((p) => p[1]));
    const unit = 10 ** Math.floor(Math.log10(peak / 4));
    const step = Math.ceil(peak / 4 / unit) * unit;
    /** @param {number} t Unix seconds to map to a horizontal pixel. */
    const x = (t) => left + ((t - start) / (end - start)) * (right - left);
    /** @param {number} v Watts to map to a vertical pixel. */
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

  /** Select the nearest reading in time. @param {PointerEvent} event */
  function inspect(event) {
    if (!data?.points.length) return;
    const bounds = canvas.getBoundingClientRect();
    const fraction = (event.clientX - bounds.left - 60) / (bounds.width - 79);
    const time = data.start + fraction * (data.end - data.start);
    const { points } = data;
    selected = points.reduce(
      (best, p, i) =>
        Math.abs(p[0] - time) < Math.abs(points[best][0] - time) ? i : best,
      0,
    );
    draw();
  }
  chart.onpointermove = chart.onpointerdown = inspect;
  /** Keep a touch selection visible after the finger lifts. @param {FocusEvent | PointerEvent} event */
  function clearSelection(event) {
    if (!("pointerType" in event) || event.pointerType !== "touch") {
      selected = null;
      draw();
    }
  }
  chart.onblur = chart.onpointerleave = clearSelection;
  /** Step through readings with the arrow keys or resume live tracking with Escape. */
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

  return {
    draw,
    /**
     * Replace the series or clear it while loading another range.
     * @param {ChartData | null} history
     * @param {number} range Duration in hours.
     */
    update(history, range) {
      data = history;
      hours = range;
      if (!history) selected = null;
      draw();
    },
  };
}
