"""Publish bounded chart changes to authenticated Server-Sent Events connections."""

import asyncio
import json
from collections.abc import AsyncGenerator, Callable

from fastapi import Request

from . import oidc
from .reports import ChartData

SESSION_INTERVAL = 15.0


class Feed:
    """Wake all current listeners after a commit without buffering readings per client."""

    def __init__(self) -> None:
        """Create the signal for the next update on the application event loop."""
        self.changed = asyncio.Event()

    def notify(self) -> None:
        """Release existing waiters and give future waiters a fresh signal."""
        previous = self.changed
        self.changed = asyncio.Event()
        previous.set()


def chart_event(read: Callable[[], str], previous: dict[int, int] | None) -> tuple[str, dict[int, int]]:
    """Send a full first frame, then just changed extrema, expired timestamps and summary fields."""
    chart: ChartData = json.loads(read())
    points = dict(chart["points"])
    payload: dict[str, object] = dict(chart)
    if previous is not None:
        payload["points"] = [(ts, watts) for ts, watts in points.items() if previous.get(ts) != watts]
        payload["remove"] = [ts for ts in previous if ts not in points]
    return "data: " + json.dumps(payload, separators=(",", ":")) + "\n\n", points


async def events(request: Request, read: Callable[[], str]) -> AsyncGenerator[str]:
    """Refresh after commits and revalidate the session even when the inverter is offline."""
    feed: Feed = request.app.state.feed
    previous = None
    while True:
        # Revocations also notify the feed. Authorization is a local dictionary lookup.
        changed = feed.changed
        denial = await oidc.authorize(request)
        if denial is not None:
            event = "expired" if denial.status_code == 401 else "unavailable"
            yield f"event: {event}\ndata: {{}}\n\n"
            return
        frame, points = await asyncio.to_thread(chart_event, read, previous)
        if changed.is_set():
            # Discard work completed concurrently with a logout or a newer reading.
            continue
        previous = points
        yield frame
        try:
            await asyncio.wait_for(changed.wait(), SESSION_INTERVAL)
        except TimeoutError:
            # The next frame is also a heartbeat and updates the offline indicator.
            pass
