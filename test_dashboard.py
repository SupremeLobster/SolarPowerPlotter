import asyncio
import base64
import datetime as dt
import io
import os
from pathlib import Path
import pickle
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

import SolarPowerPlotterWeb as solar
import devices


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "data.sqlite3"
        self.now = int(time.time())
        solar.cache.clear()
        solar.db = solar.open_database(self.path)
        self.addCleanup(lambda: solar.db.close())
        self.enterContext(patch.object(solar.app.state, "qts", None, create=True))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=solar.app),
                                       base_url="https://solar.example.org")
        self.addAsyncCleanup(self.client.aclose)
        validation = patch("qts.validate", return_value=200)
        validation.start()
        self.addCleanup(validation.stop)

    async def test_retention_and_reload(self):
        solar.record(self.now - solar.YEAR, 999)
        solar.record(self.now - solar.YEAR + 10, 123)
        solar.record(self.now, None)
        self.assertEqual(solar.db.execute("SELECT watts FROM readings").fetchall(), [(123,)])
        solar.db.close()
        solar.db = solar.open_database(self.path)
        self.assertEqual((await self.client.get("/currentPower")).text, "123")
        solar.record(self.now + 10, None)
        self.assertIsNone(solar.latest())

    async def test_legacy_import(self):
        dates = [dt.datetime.fromtimestamp(self.now - age) for age in (solar.YEAR + 10, 30)]
        path = self.path.with_name("legacy.sqlite3")
        path.with_suffix(".pkl").write_bytes(pickle.dumps((dates, [99, 0], 0, 99, dates[0])))
        for _ in range(2):
            db = solar.open_database(path)
            self.assertEqual(db.execute("SELECT watts FROM readings").fetchall(), [(0,)])
            db.close()

    async def test_chart(self):
        self.assertEqual((await self.client.get("/api/history")).json()["points"], [])
        self.assertEqual((await self.client.get("/api/history?hours=2")).status_code, 400)
        count = solar.DAY // solar.POLL_SECONDS
        with solar.db:
            solar.db.executemany("INSERT INTO readings VALUES (?, ?)",
                                 ((self.now - i*5, 1234 if i == 15000 else 100)
                                  for i in range(count)))
        url = "/api/history?hours=24"
        result = (await self.client.get(url)).json()
        self.assertLessEqual(len(result["points"]), 1202)
        self.assertEqual(max(v for t, v in result["points"]), 1234)
        self.assertEqual(result["count"], count)
        with patch.object(solar, "chart_data", side_effect=AssertionError):
            self.assertEqual((await self.client.get(url)).json(), result)
        solar.record(self.now + 5, 333)
        self.assertEqual((await self.client.get(url)).json()["points"][-1][1], 333)
        self.assertEqual(len((await self.client.get(url + "&format=csv")).content.splitlines()), count + 1)

    async def test_calendar(self):
        then = self.now - 200 * solar.DAY
        solar.record(then, 567)
        solar.record(self.now, 0)
        url = "/api/history?date=" + dt.date.fromtimestamp(then).isoformat()
        self.assertEqual((await self.client.get(url)).json()["points"], [[then, 567]])
        self.assertEqual((await self.client.get("/api/history?date=2001-01-01")).status_code, 400)
        self.assertEqual((await self.client.get("/api/history")).json()["points"], [[self.now, 0]])

    async def test_offline_transition(self):
        solar.record(self.now, 0)
        self.assertTrue((await self.client.get("/api/history")).json()["live"])
        with patch("time.time", return_value=self.now + 20):
            self.assertFalse((await self.client.get("/api/history")).json()["live"])

    async def test_separate_inverter_authentication(self):
        def respond(request):
            self.assertEqual(base64.b64decode(request.headers["Authorization"].split()[1]),
                             b"collector:test-only")
            return httpx.Response(200, content=b'var webdata_now_p = "123";')

        secret = self.path.with_name("password")
        secret.write_text("test-only")
        with patch.dict(os.environ, INVERTER_PASSWORD_FILE=str(secret)):
            password = solar.inverter_password()
        async with devices.client(auth=("collector", password),
                                  transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(await solar.fetch_data(client), 123)
            self.assertFalse(client.follow_redirects)
        for route in ("/", "/api/history", "/currentPower", "/maxPowerLast12h", "/plot.png"):
            page = await self.client.get(route)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(b"test-only", page.content)
            if route == "/plot.png":
                self.assertTrue(page.content.startswith(b"\x89PNG"))
            self.assertEqual((await self.client.post(route)).status_code, 405)

    async def test_legacy_rejects_unexpected_types(self):
        path = self.path.with_suffix(".pkl")
        path.write_bytes(pickle.dumps(Path("unexpected")))
        with self.assertRaises(pickle.UnpicklingError):
            list(solar.legacy_rows(path, self.now))

    async def test_installable_dashboard(self):
        manifest_url = "/static/manifest.webmanifest"
        self.assertIn(manifest_url, (await self.client.get("/")).text)
        manifest = (await self.client.get(manifest_url)).json()
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["display"], "standalone")
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        for icon in manifest["icons"]:
            response = await self.client.get(icon["src"])
            self.assertEqual(response.headers["content-type"], "image/png")
            with Image.open(io.BytesIO(response.content)) as image:
                self.assertEqual(image.width, int(icon["sizes"].split("x")[0]))
                alpha = image.convert("RGBA").getpixel((0, 0))[3]
                self.assertEqual(alpha, 255 if icon.get("purpose") == "maskable" else 0)
        response = await self.client.get("/sw.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])

    async def test_lifespan(self):
        collected = asyncio.Event()
        async def sample(inverter):
            collected.set()
            return 888
        self.db_cleanup = solar.db
        self.addCleanup(setattr, solar, "db", self.db_cleanup)
        with patch.dict(os.environ, QNAP_URL="https://solar.example.org:9443",
                        INVERTER_USER="collector", INVERTER_PASSWORD="test-only"), \
                patch.object(solar, "DATA_FILE", self.path), patch.object(solar, "fetch_data", sample):
            async with solar.lifespan(solar.app):
                await asyncio.wait_for(collected.wait(), 1)
                nas = solar.app.state.qts
            self.assertTrue(nas.is_closed)
            self.assertEqual(self.db_cleanup.execute("SELECT watts FROM readings").fetchone(), (888,))


if __name__ == "__main__":
    unittest.main()
