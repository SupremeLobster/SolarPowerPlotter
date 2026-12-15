"""Build chart summaries, CSV exports and legacy PNG plots from stored readings."""

import datetime as dt
import io
import json
import threading
import time
from collections.abc import Iterator, Sequence
from typing import NotRequired, TypedDict

from .i18n import CATALOGS, DEFAULT
from .storage import DAY, YEAR, Reading, Readings


class ChartData(TypedDict):
    """Chart bounds in Unix seconds and sampled points, with summaries for nonempty ranges."""

    start: int
    end: int
    points: list[Reading]
    live: bool
    today: str
    earliest: str
    average: NotRequired[int]
    count: NotRequired[int]


def peak_12h(rows: Sequence[Reading]) -> Reading:
    """Find the most recent peak in the last 12 hours of nonempty chronological rows."""
    cutoff = rows[-1][0] - DAY / 2
    return max((row for row in reversed(rows) if row[0] > cutoff), key=lambda row: row[1])


def chart_data(rows: Sequence[Reading], start: int, end: int, live: bool) -> str:
    """Serialize a chart with full-range statistics and a reduced set of extrema and endpoints."""
    result = ChartData(
        start=start,
        end=end,
        points=[],
        live=live,
        today=dt.date.today().isoformat(),
        earliest=dt.date.fromtimestamp(time.time() - YEAR).isoformat(),
    )
    if rows:
        result["average"] = round(sum(v for _, v in rows) / len(rows))
        result["count"] = len(rows)
        # Keep local extrema and endpoints while limiting the chart payload.
        step = (len(rows) + 599) // 600
        samples = {rows[0], rows[-1]}
        for i in range(0, len(rows), step):
            group = rows[i : i + step]
            samples.add(min(group, key=lambda row: row[1]))
            samples.add(max(group, key=lambda row: row[1]))
        result["points"] = sorted(samples)
    return json.dumps(result, separators=(",", ":"))


def csv_rows(rows: Sequence[Reading], lang: str = DEFAULT) -> Iterator[str]:
    """Yield a CSV header and batches of local timestamps and power in watts."""
    yield CATALOGS[lang]["csv"] + "\n"
    # Batch rows to avoid one thread handoff per sample in StreamingResponse.
    for i in range(0, len(rows), 512):
        yield "".join(
            f"{dt.datetime.fromtimestamp(t).isoformat()},{v}\n" for t, v in rows[i : i + 512]
        )


def render_png(rows: list[Reading], lang: str = DEFAULT) -> bytes:
    """Render a legacy power plot, loading Matplotlib only when a PNG is requested."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from numpy import asarray

    labels = CATALOGS[lang]
    fig = Figure(figsize=(16, 6))
    ax = fig.subplots()
    ax.set(title=labels["plot"], xlabel=labels["xAxis"], ylabel=labels["yAxis"])
    ax.grid(True)
    if rows:
        times = asarray([dt.datetime.fromtimestamp(t) for t, _ in rows])
        ax.plot(times, [v for _, v in rows])
        t, v = peak_12h(rows)
        ax.plot(
            asarray([dt.datetime.fromtimestamp(t)]), [v], "ro", label=f"{labels['plotPeak']}: {v} W"
        )
        ax.plot(times[-1:], [rows[-1][1]], "go", label=f"{labels['plotLast']}: {rows[-1][1]} W")
        ax.legend()
        fig.autofmt_xdate()
    output = io.BytesIO()
    FigureCanvasAgg(fig).print_png(output)  # type: ignore[no-untyped-call]  # Untyped Agg API.
    return output.getvalue()


class Reports:
    """Cache only the latest chart per range and one PNG per application."""

    def __init__(self, store: Readings) -> None:
        """Create independent locks for JSON summaries and Matplotlib rendering."""
        self.store = store
        self._charts: dict[int, tuple[tuple[int, bool, dt.date], str]] = {}
        self._chart_lock = threading.Lock()
        self._plot_lock = threading.Lock()
        self._png: bytes | None = None
        self._png_key: tuple[int, str] | None = None

    def recent_chart(self, hours: int) -> str:
        """Reuse a summary until the readings, live status or local date change."""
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

    def plot(self, lang: str = DEFAULT) -> bytes:
        """Reuse one PNG while the store revision and display language are unchanged."""
        with self._plot_lock:
            revision, last = self.store.snapshot()
            if self._png is None or (revision, lang) != self._png_key:
                rows = self.store.recent(24, last[0]) if last else []
                self._png = render_png(rows, lang)
                self._png_key = (revision, lang)
            return self._png
