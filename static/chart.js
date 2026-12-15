// Own the canvas and its pointer, keyboard and resize events.
export function createChart(chart, { format, clock, tick }) {
  const canvas = chart.querySelector("canvas");
  const ctx = canvas.getContext("2d");
  const tooltip = chart.querySelector("output");
  let data, hours, selected;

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
    const color = (key) => style.getPropertyValue("--" + key).trim();
    const left = 60,
      right = w - 19,
      bottom = h - 32,
      top = 16;
    const peak = Math.max(4, ...points.map((p) => p[1]));
    const unit = 10 ** Math.floor(Math.log10(peak / 4));
    const step = Math.ceil(peak / 4 / unit) * unit;
    const x = (t) => left + ((t - start) / (end - start)) * (right - left);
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

  function inspect(event) {
    if (!data?.points.length) return;
    const bounds = canvas.getBoundingClientRect();
    const fraction = (event.clientX - bounds.left - 60) / (bounds.width - 79);
    const time = data.start + fraction * (data.end - data.start);
    selected = data.points.reduce(
      (best, p, i) =>
        Math.abs(p[0] - time) < Math.abs(data.points[best][0] - time)
          ? i
          : best,
      0,
    );
    draw();
  }
  chart.onpointermove = chart.onpointerdown = inspect;
  chart.onblur = chart.onpointerleave = (event) => {
    if (event.pointerType !== "touch") {
      selected = null;
      draw();
    }
  };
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
    update(history, range) {
      data = history;
      hours = range;
      if (!history) selected = null;
      draw();
    },
  };
}
