"""Regression tests for incremental chart delivery and OIDC session expiry."""

import asyncio
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request, Response

from solarview import live, oidc, reports


class StreamTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the stream iterator without buffering an infinite HTTP response."""

    def setUp(self) -> None:
        """Create an isolated app with one collector signal."""
        app = FastAPI()
        self.feed = live.Feed()
        app.state.feed = self.feed
        self.request = Request({"type": "http", "app": app})

    async def test_updates(self) -> None:
        """Coalesce rapid writes and discard obsolete points, including a replaced zero."""
        rows = [(1, 123), (2, 0), (3, 10)]

        def snapshot() -> str:
            """Build a snapshot using the same serializer as the HTTP API."""
            return reports.chart_data(rows, 0, 10, True)

        self.enterContext(patch.object(oidc, "authorize", return_value=None))
        stream = live.events(self.request, snapshot)
        first = json.loads((await anext(stream)).removeprefix("data: "))
        self.assertNotIn("remove", first)
        self.assertEqual(first["points"], [[1, 123], [2, 0], [3, 10]])
        rows[:] = [(2, 100), (3, 10), (4, 0), (5, 90)]
        self.feed.notify()
        self.feed.notify()
        frame = await asyncio.wait_for(anext(stream), 1)
        update = json.loads(frame.removeprefix("data: "))
        self.assertEqual(update["points"], [[2, 100], [4, 0], [5, 90]])
        self.assertEqual(update["remove"], [1])
        self.assertEqual(update["count"], 4)
        self.assertEqual(update["average"], 50)
        await stream.aclose()

    async def test_idle_expiry(self) -> None:
        """Send a heartbeat during an outage, then close when OIDC denies access."""
        with (
            patch.object(live, "SESSION_INTERVAL", 0.05),
            patch.object(oidc, "authorize", side_effect=[None, None, Response(status_code=401)]),
        ):
            stream = live.events(self.request, lambda: reports.chart_data([], 0, 10, False))
            self.assertTrue((await anext(stream)).startswith("data: "))
            self.assertTrue((await anext(stream)).startswith("data: "))
            self.assertIn("event: expired", await anext(stream))
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)

    async def test_unavailable_session(self) -> None:
        """Distinguish an OIDC outage from confirmed expiry and stop sending readings."""
        with (
            patch.object(live, "SESSION_INTERVAL", 0),
            patch.object(oidc, "authorize", return_value=Response(status_code=503)),
        ):
            stream = live.events(self.request, lambda: self.fail("unexpected reading"))
            self.assertIn("event: unavailable", await anext(stream))
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)

    def test_long_range_delta(self) -> None:
        """Sliding a full day should preserve interior buckets and all summary statistics."""
        rows = [(ts, ts % 37) for ts in range(5, 86401, 5)]
        _, previous = live.chart_event(lambda: reports.chart_data(rows, 0, 86400, True), None)
        rows = rows[1:] + [(86405, 999)]
        frame, points = live.chart_event(lambda: reports.chart_data(rows, 5, 86405, True), previous)
        delta = json.loads(frame.removeprefix("data: "))
        self.assertLess(len(delta["points"]), 6)
        self.assertEqual(delta["count"], len(rows))
        self.assertEqual(points[86405], 999)
