import datetime as dt
import json
import os
from pathlib import Path
import pickle
import tempfile
import time
import unittest
from unittest.mock import patch

import SolarPowerPlotterWeb as solar


class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "data.sqlite3"
        self.now = int(time.time())
        solar.cache.clear()
        solar.db = solar.open_database(self.path)
        self.addCleanup(lambda: solar.db.close())
        self.client = solar.app.test_client()
        validation = patch("qts.validate", return_value=200)
        validation.start()
        self.addCleanup(validation.stop)

    def test_retention_and_reload(self):
        solar.record(self.now - solar.YEAR, 999)
        solar.record(self.now - solar.YEAR + 10, 123)
        solar.record(self.now, None)
        self.assertEqual(solar.db.execute("SELECT watts FROM readings").fetchall(), [(123,)])
        solar.db.close()
        solar.db = solar.open_database(self.path)
        self.assertEqual(self.client.get("/currentPower").text, "123")
        solar.record(self.now + 10, None)
        self.assertIsNone(solar.latest())

    def test_legacy_import(self):
        dates = [dt.datetime.fromtimestamp(self.now - age) for age in (solar.YEAR + 10, 30)]
        path = self.path.with_name("legacy.sqlite3")
        path.with_suffix(".pkl").write_bytes(pickle.dumps((dates, [99, 0], 0, 99, dates[0])))
        for _ in range(2):
            db = solar.open_database(path)
            self.assertEqual(db.execute("SELECT watts FROM readings").fetchall(), [(0,)])
            db.close()

    def test_chart(self):
        self.assertEqual(self.client.get("/api/history").json["points"], [])
        self.assertEqual(self.client.get("/api/history?hours=2").status_code, 400)
        count = solar.DAY // solar.POLL_SECONDS
        with solar.db:
            solar.db.executemany("INSERT INTO readings VALUES (?, ?)",
                                 ((self.now - i*5, 1234 if i == 15000 else 100)
                                  for i in range(count)))
        url = "/api/history?hours=24"
        result = self.client.get(url).json
        self.assertLessEqual(len(result["points"]), 1202)
        self.assertEqual(max(v for t, v in result["points"]), 1234)
        self.assertEqual(result["count"], count)
        with patch.object(solar, "chart_data", side_effect=AssertionError):
            self.assertEqual(self.client.get(url).json, result)
        solar.record(self.now + 5, 333)
        self.assertEqual(self.client.get(url).json["points"][-1][1], 333)
        self.assertEqual(len(self.client.get(url + "&format=csv").data.splitlines()), count + 1)

    def test_calendar(self):
        then = self.now - 200 * solar.DAY
        solar.record(then, 567)
        solar.record(self.now, 0)
        url = "/api/history?date=" + dt.date.fromtimestamp(then).isoformat()
        self.assertEqual(self.client.get(url).json["points"], [[then, 567]])
        self.assertEqual(self.client.get("/api/history?date=2001-01-01").status_code, 400)
        self.assertEqual(self.client.get("/api/history").json["points"], [[self.now, 0]])

    def test_offline_transition(self):
        solar.record(self.now, 0)
        self.assertTrue(self.client.get("/api/history").json["live"])
        with patch("time.time", return_value=self.now + 20):
            self.assertFalse(self.client.get("/api/history").json["live"])

    def test_separate_inverter_authentication(self):
        secret = self.path.with_name("password")
        secret.write_text("test-only")
        with patch.dict(os.environ, INVERTER_USER="collector", INVERTER_PASSWORD_FILE=str(secret)), \
                patch.object(solar.session, "get") as get:
            response = get.return_value.__enter__.return_value
            response.status_code = 200
            response.headers = {}
            response.raw.read.return_value = b'var webdata_now_p = "123";'
            self.assertEqual(solar.fetch_data(), 123)
            self.assertEqual(get.call_args.kwargs["auth"], ("collector", "test-only"))
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            response.status_code = 302
            self.assertIsNone(solar.fetch_data())
            for route in ("/", "/api/history", "/currentPower", "/maxPowerLast12h"):
                page = self.client.get(route)
                self.assertEqual(page.status_code, 200)
                self.assertNotIn(b"test-only", page.data)
                self.assertEqual(self.client.post(route).status_code, 405)

    def test_legacy_rejects_unexpected_types(self):
        path = self.path.with_suffix(".pkl")
        path.write_bytes(pickle.dumps(Path("unexpected")))
        with self.assertRaises(pickle.UnpicklingError):
            list(solar.legacy_rows(path, self.now))

    def test_installable_dashboard(self):
        manifest_url = "/static/manifest.webmanifest"
        self.assertIn(manifest_url, self.client.get("/").text)
        with self.client.get(manifest_url) as response:
            manifest = json.loads(response.data)
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["display"], "standalone")
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        for icon in manifest["icons"]:
            with self.client.get(icon["src"]) as response:
                self.assertEqual(response.mimetype, "image/png")
                self.assertEqual(int.from_bytes(response.data[16:20], "big"),
                                 int(icon["sizes"].split("x")[0]))
        with self.client.get("/sw.js") as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn("javascript", response.mimetype)


if __name__ == "__main__":
    unittest.main()
