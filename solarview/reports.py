"""Build chart summaries and CSV exports from stored readings."""

import calendar
import datetime as dt
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from itertools import groupby
from typing import NotRequired, TypedDict

from .energy import EnergyTotal, midnight
from .i18n import CATALOGS, DEFAULT
from .storage import Reading, Readings, retention_cutoff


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


def chart_data(rows: Sequence[Reading], start: int, end: int, live: bool) -> str:
    """Serialize a chart with full-range statistics and a reduced set of extrema and endpoints."""
    result = ChartData(
        start=start,
        end=end,
        points=[],
        live=live,
        today=dt.date.today().isoformat(),
        earliest=dt.date.fromtimestamp(retention_cutoff(int(time.time()))).isoformat(),
    )
    if rows:
        result["average"] = round(sum(v for _, v in rows) / len(rows))
        result["count"] = len(rows)
        # Align buckets to wall time so sliding a range changes only its edges.
        if len(rows) <= 1200:
            result["points"] = list(rows)
        else:
            width = (end - start + 598) // 599
            samples = {rows[0], rows[-1]}
            for _, bucket in groupby(rows, key=lambda row: row[0] // width):
                group = list(bucket)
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


type Profile = list[float | None]


def mean_profile(days: Sequence[Profile]) -> Profile:
    """Give each observed day equal weight at each local quarter hour, preserving gaps."""
    result: Profile = []
    for index in range(96):
        samples = [value for day in days if (value := day[index]) is not None]
        result.append(round(sum(samples) / len(samples), 2) if samples else None)
    return result


class Reports:
    """Cache the latest JSON chart for each supported time range."""

    def __init__(self, store: Readings) -> None:
        """Guard the shared chart cache against concurrent requests."""
        self.store = store
        self._charts: dict[int, tuple[tuple[int, bool, dt.date], str]] = {}
        self._chart_lock = threading.Lock()

        self._profiles: OrderedDict[dt.date, Profile] = OrderedDict()
        self._profile_lock = threading.Lock()

    def profile(self, date: dt.date, now: int) -> Profile:
        """Align power to Madrid clock time and merge both occurrences of a repeated hour."""
        start = midnight(date)
        end = midnight(date + dt.timedelta(days=1))
        cutoff = retention_cutoff(now)
        complete = start > cutoff and end <= now
        with self._profile_lock:
            if complete and date in self._profiles:
                self._profiles.move_to_end(date)
                return self._profiles[date]
            slots: list[list[float]] = [[] for _ in range(96)]
            for ts, watts in self.store.quarter_hours(max(start, cutoff + 1), min(now + 1, end)):
                local = dt.datetime.fromtimestamp(ts)
                slots[local.hour * 4 + local.minute // 15].append(watts)
            values: Profile = [round(sum(slot) / len(slot), 2) if slot else None for slot in slots]
            if complete:
                self._profiles[date] = values
                if len(self._profiles) > 192:
                    self._profiles.popitem(last=False)
            return values

    def month_profile(self, selected: dt.date, now: int) -> Profile:
        """Average prior completed dates in the same calendar month across retained years."""
        first = dt.date.fromtimestamp(self.store.earliest(retention_cutoff(now), now))
        today = dt.date.fromtimestamp(now)
        days: list[Profile] = []
        for year in range(first.year, today.year + 1):
            for day in range(1, calendar.monthrange(year, selected.month)[1] + 1):
                date = dt.date(year, selected.month, day)
                if first <= date < today and date != selected:
                    days.append(self.profile(date, now))
        return mean_profile(days)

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

    def energy(self, now: int) -> dict[str, EnergyTotal]:
        """Aggregate retained kWh by ISO day, month and year, counting missing time as uncovered."""
        cutoff = retention_cutoff(now)
        day = dt.date.fromtimestamp(self.store.earliest(cutoff, now))
        today = dt.date.fromtimestamp(now)
        totals: dict[str, EnergyTotal] = {}
        while day <= today:
            tomorrow = day + dt.timedelta(days=1)
            start, end = midnight(day), midnight(tomorrow)
            kwh, covered = self.store.day_total(start, end, cutoff, now)
            iso = day.isoformat()
            for key, first in (
                (iso, day),
                (iso[:7], day.replace(day=1)),
                (iso[:4], day.replace(month=1, day=1)),
            ):
                if key not in totals:
                    totals[key] = EnergyTotal(kwh=0.0, covered=0, elapsed=0)
                period = totals[key]
                period["kwh"] += kwh
                period["covered"] += covered
                period["elapsed"] = min(now, end) - midnight(first)
            day = tomorrow
        return totals
