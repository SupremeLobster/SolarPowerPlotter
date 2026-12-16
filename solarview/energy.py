"""Estimate generated energy from closely spaced, instantaneous power readings."""

import datetime as dt
from itertools import pairwise
from typing import TypedDict

MAX_GAP = 15  # Three nominal five-second polling intervals.


class EnergyTotal(TypedDict):
    """Energy in kWh and observed versus elapsed seconds in a Madrid calendar period."""

    kwh: float
    covered: int
    elapsed: int


def midnight(day: dt.date) -> int:
    """Return local midnight in Unix seconds, respecting daylight saving changes."""
    return int(dt.datetime.combine(day, dt.time()).timestamp())


def integrate(rows: list[tuple[int, int]], start: int, end: int) -> tuple[float, int]:
    """Integrate adjacent samples, clipping linear segments at the day's boundaries."""
    watt_seconds = 0.0
    covered = 0
    for (a, watts_a), (b, watts_b) in pairwise(rows):
        left, right = max(a, start), min(b, end)
        if b - a > MAX_GAP or left >= right:
            continue
        # The mean of a linear segment is its power at the midpoint.
        fraction = (left + right - 2 * a) / (2 * (b - a))
        watt_seconds += (watts_a + fraction * (watts_b - watts_a)) * (right - left)
        covered += right - left
    return watt_seconds / 3_600_000, covered
