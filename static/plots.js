import { t } from "./language.js";

/** @typedef {{label:string,values:(number|null)[],bars?:boolean,dashed?:boolean}} Series */
const number = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 1 });

/** Create an inspectable chart with a persistent readout for touch and keyboard use.
 * @param {string} id @param {string} title @param {string[]} labels @param {string} unit
 */
export function plot(id, title, labels, unit) {
  const host = /** @type {HTMLElement} */ (document.getElementById(id));
  const canvas = document.createElement("canvas");
  const legend = document.createElement("div");
  legend.className = "plot-key";
  legend.setAttribute("aria-live", "polite");
  canvas.tabIndex = 0;
  canvas.setAttribute("aria-label", title + ". " + t.inspect);
  host.append(canvas, legend);
  const ctx = /** @type {CanvasRenderingContext2D} */ (canvas.getContext("2d"));
  /** @type {Series[]} */
  let series = [];
  let index = -1;
  const left = 49;
  /** Redraw the axes and preserve missing intervals as gaps. */
  function draw() {
    const w = canvas.clientWidth,
      h = canvas.clientHeight;
    if (!w || !h) return;
    if (!series.length) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      legend.textContent = t.noEnergy;
      return;
    }
    const ratio = window.devicePixelRatio || 1;
    canvas.width = w * ratio;
    canvas.height = h * ratio;
    ctx.scale(ratio, ratio);
    const style = getComputedStyle(canvas);
    /** @param {string} name */
    const color = (name) => style.getPropertyValue("--" + name).trim();
    const bottom = h - 29,
      step = (w - left - 9) / labels.length;
    const peak = Math.max(
      1,
      ...series.flatMap((s) => s.values.map((v) => v ?? 0)),
    );
    const scale = 10 ** Math.floor(Math.log10(peak / 4));
    const max = Math.ceil(peak / (4 * scale)) * scale * 4;
    /** @param {number} i */
    const x = (i) => left + step * (i + 0.5);
    /** @param {number} value */
    const y = (value) => bottom - ((bottom - 14) * value) / max;
    ctx.font = "11px system-ui";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillStyle = color("muted");
    ctx.strokeStyle = color("border");
    for (let i = 0; i <= 4; i++) {
      const n = (max * i) / 4;
      ctx.fillText(number.format(n), left - 6, y(n), left - 8);
      ctx.beginPath();
      ctx.moveTo(left, y(n));
      ctx.lineTo(w - 9, y(n));
      ctx.stroke();
    }
    ctx.textAlign = "center";
    const stride = labels.length === 12 ? (w < 460 ? 2 : 1) : w < 460 ? 24 : 12;
    for (let i = 0; i < labels.length; i += stride)
      ctx.fillText(labels[i], x(i), bottom + 16);
    ctx.fillStyle = color("border");
    ctx.fillRect(
      x(index) - Math.max(1, step * 0.46),
      8,
      Math.max(2, step * 0.92),
      bottom - 8,
    );
    const bars = series.filter((s) => s.bars).length;
    const focus = document.createElement("strong");
    focus.textContent = labels[index];
    legend.replaceChildren(focus);
    series.forEach((s, j) => {
      const ink = color(s.dashed ? "ink" : "series-" + j);
      ctx.strokeStyle = ctx.fillStyle = ink;
      ctx.lineWidth = 2.3;
      ctx.lineJoin = "round";
      ctx.setLineDash(s.dashed ? [5, 4] : []);
      ctx.beginPath();
      s.values.forEach((v, i) => {
        if (v === null) return;
        if (s.bars) {
          const width = (step * 0.8) / bars;
          ctx.fillRect(
            x(i) - step * 0.4 + j * width,
            y(v),
            Math.max(1, width - 1),
            bottom - y(v),
          );
        } else if (s.values[i - 1] == null) ctx.moveTo(x(i), y(v));
        else ctx.lineTo(x(i), y(v));
      });
      ctx.stroke();
      ctx.setLineDash([]);
      if (!s.bars)
        s.values.forEach((v, i) => {
          if (
            v === null ||
            (i !== index &&
              labels.length > 12 &&
              (s.values[i - 1] != null || s.values[i + 1] != null))
          )
            return;
          ctx.beginPath();
          ctx.arc(x(i), y(v), i === index ? 4 : 2.5, 0, Math.PI * 2);
          ctx.fill();
        });
      const entry = document.createElement("span");
      entry.style.borderColor = ink;
      const v = s.values[index];
      entry.textContent =
        s.label + " · " + (v === null ? "—" : number.format(v) + " " + unit);
      legend.append(entry);
    });
  }
  /** @param {number} next */
  function inspect(next) {
    const value = Math.max(0, Math.min(labels.length - 1, next));
    if (index !== value) {
      index = value;
      draw();
    }
  }
  canvas.onpointermove = canvas.onpointerdown = (event) => {
    inspect(
      Math.floor(
        ((event.offsetX - left) * labels.length) /
          (canvas.clientWidth - left - 9),
      ),
    );
  };
  canvas.onkeydown = (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    inspect(index + (event.key === "ArrowLeft" ? -1 : 1));
  };
  new ResizeObserver(draw).observe(canvas);
  new MutationObserver(draw).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["class"],
  });
  /** @param {Series[]} next @param {number} initial */
  return function update(next, initial) {
    series = next;
    if (index < 0) index = initial;
    draw();
  };
}
