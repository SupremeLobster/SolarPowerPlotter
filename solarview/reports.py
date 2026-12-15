"""Build chart summaries, CSV exports and legacy PNG plots from stored readings."""

import datetime as dt
import io
import json
import threading
import time

from .storage import DAY, YEAR, Reading, Readings


def peak_12h(rows):
    cutoff = rows[-1][0] - DAY / 2
    return max((row for row in reversed(rows) if row[0] > cutoff),
               key=lambda row: row[1])


def chart_data(rows, start, end, live):
    result = dict(start=start, end=end, points=[], live=live,
                  today=dt.date.today().isoformat(),
                  earliest=dt.date.fromtimestamp(time.time() - YEAR).isoformat())
    if rows:
        result["average"] = round(sum(v for _, v in rows) / len(rows))
        result["count"] = len(rows)
        # Keep local extrema and endpoints while limiting the chart payload.
        step = (len(rows) + 599) // 600
        samples = {rows[0], rows[-1]}
        for i in range(0, len(rows), step):
            group = rows[i:i + step]
            samples.add(min(group, key=lambda row: row[1]))
            samples.add(max(group, key=lambda row: row[1]))
        result["points"] = sorted(samples)
    return json.dumps(result, separators=(",", ":"))


def csv_rows(rows: list[Reading]):
    yield "Time (Europe/Madrid),Power (W)\n"
    # Batch rows to avoid one thread handoff per sample in StreamingResponse.
    for i in range(0, len(rows), 512):
        yield "".join(f"{dt.datetime.fromtimestamp(t).isoformat()},{v}\n"
                      for t, v in rows[i:i + 512])


def render_png(rows: list[Reading]) -> bytes:
    # Only legacy PNG clients need to load the plotting libraries.
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    fig = Figure(figsize=(16, 6))
    ax = fig.subplots()
    ax.set(title="Solar Power Generation", xlabel="Time (last 24 hours)", ylabel="Power (W)")
    ax.grid(True)
    if rows:
        ax.plot([dt.datetime.fromtimestamp(t) for t, _ in rows], [v for _, v in rows])
        t, v = peak_12h(rows)
        ax.plot(dt.datetime.fromtimestamp(t), v, "ro", label=f"Peak (12h): {v} W")
        ax.plot(dt.datetime.fromtimestamp(rows[-1][0]), rows[-1][1], "go",
                label=f"Last: {rows[-1][1]} W")
        ax.legend()
        fig.autofmt_xdate()
    output = io.BytesIO()
    FigureCanvasAgg(fig).print_png(output)
    return output.getvalue()


class Reports:
    """Cache only the latest chart per range and one PNG per application."""

    def __init__(self, store: Readings):
        self.store = store
        self._charts = {}
        self._chart_lock = threading.Lock()
        self._plot_lock = threading.Lock()
        self._png = None
        self._png_revision = None

    def recent_chart(self, hours: int) -> str:
        # Keep chart/plot work outside the SQLite lock so polling can continue.
        with self._chart_lock:
            revision, last = self.store.snapshot()
            now = int(time.time())
            end = last[0] if last else now
            live = bool(last and 0 <= now - end < 15)
            key = (revision, live, dt.date.today())
            cached = self._charts.get(hours)
            if cached and cached[0] == key:
                return cached[1]
            start = end - hours * 3600
            rows = self.store.recent(hours, end)
            body = chart_data(rows, start, end, live)
            if last:
                self._charts[hours] = (key, body)
            return body

    def plot(self) -> bytes:
        with self._plot_lock:
            revision, last = self.store.snapshot()
            if revision != self._png_revision:
                rows = self.store.recent(24, last[0]) if last else []
                self._png = render_png(rows)
                self._png_revision = revision
            return self._png
