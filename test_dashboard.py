"""Dashboard, storage and collector regression tests."""

import asyncio
import base64
import datetime as dt
import io
import json
import os
import pickle
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image

import SolarPowerPlotterWeb as solar
from solarview import devices, energy, i18n, inverter, reports, storage


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    """Exercise dashboard requests against an isolated SQLite store."""

    def setUp(self) -> None:
        """Create a temporary database and bypass OIDC validation for dashboard tests."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "data.sqlite3"
        self.now = int(time.time())
        self.store = storage.Readings(self.path)
        self.addCleanup(lambda: self.store.close())
        self.enterContext(
            patch.object(solar.app.state, "reports", reports.Reports(self.store), create=True)
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=solar.app), base_url="https://solar.example.org"
        )
        self.addAsyncCleanup(self.client.aclose)
        validation = patch("solarview.oidc.authorize", return_value=None)
        validation.start()
        self.addCleanup(validation.stop)

    async def test_retention_and_reload(self) -> None:
        """Check the five-year cutoff across restarts and missed samples."""
        cutoff = storage.retention_cutoff(self.now)
        self.store.record(cutoff, 999)
        self.store.record(cutoff + 10, 123)
        self.store.record(self.now, None)
        self.assertEqual(self.store.between(0, self.now), [(cutoff + 10, 123)])
        self.store.close()
        self.store = storage.Readings(self.path)
        solar.app.state.reports = reports.Reports(self.store)
        history = (await self.client.get("/api/history")).json()
        self.assertEqual(history["points"], [[cutoff + 10, 123]])
        self.store.record(self.now + 10, None)
        self.assertEqual(self.store.recent(24), [])

    async def test_five_year_history(self) -> None:
        """Keep older dates browsable and restore their energy after restarting SQLite."""
        ts = int(dt.datetime.combine(
            dt.date.today() - dt.timedelta(days=4 * 365), dt.time(12)
        ).timestamp())
        iso = dt.date.fromtimestamp(ts).isoformat()
        self.store.record(ts, 1000)
        self.store.record(ts + 10, 1000)
        history = (await self.client.get("/api/history?date=" + iso)).json()
        self.assertEqual(history["points"][0], [ts, 1000])
        self.assertLess(history["earliest"], iso)
        self.assertEqual((await self.client.get("/api/history?date=2000-01-01")).status_code, 400)
        start = energy.midnight(dt.date.fromtimestamp(ts))
        end = energy.midnight(dt.date.fromtimestamp(ts) + dt.timedelta(days=1))
        cutoff = storage.retention_cutoff(self.now)
        total = self.store.day_total(start, end, cutoff, self.now)
        self.store.close()
        self.store = storage.Readings(self.path)
        with patch.object(storage, "integrate", side_effect=AssertionError):
            self.assertEqual(self.store.day_total(start, end, cutoff, self.now), total)
        self.store.record(self.now + 2 * 365 * storage.DAY, None)
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM daily_energy").fetchone()[0], 0)

    def test_leap_retention(self) -> None:
        """Use calendar years including intervening leap days."""
        for year, day, expected in [(2028, 29, 28), (2029, 28, 28)]:
            now = dt.datetime(year, 2, day, 12, tzinfo=dt.UTC)
            cutoff = storage.retention_cutoff(int(now.timestamp()))
            self.assertEqual(cutoff, now.replace(year=year - 5, day=expected).timestamp())

    async def test_legacy_import(self) -> None:
        """Verify that a legacy file imports once and preserves zero-watt readings."""
        dates = [dt.datetime.fromtimestamp(ts) for ts in (storage.retention_cutoff(self.now)-10, self.now-30)]
        path = self.path.with_name("legacy.sqlite3")
        path.with_suffix(".pkl").write_bytes(pickle.dumps((dates, [99, 0], 0, 99, dates[0])))
        for _ in range(2):
            db = storage.open_database(path)
            self.assertEqual(db.execute("SELECT watts FROM readings").fetchall(), [(0,)])
            db.close()

    def test_profile_dst(self) -> None:
        """Keep local clock slots stable across both Madrid daylight saving transitions."""
        self.addCleanup(time.tzset)
        self.enterContext(patch.dict(os.environ, TZ="Europe/Madrid"))
        time.tzset()
        report = reports.Reports(self.store)
        now = energy.midnight(dt.date(2026, 12, 1))
        spring = dt.date(2026, 3, 29)
        autumn = dt.date(2026, 10, 25)
        for date in (spring, autumn):
            start = energy.midnight(date)
            self.store.record(start + 7200, 100)
            self.store.record(start + 10800, 300)
        march = report.profile(spring, now)
        october = report.profile(autumn, now)
        self.assertEqual(march[8:12], [None] * 4)
        self.assertEqual(march[12], 100)
        self.assertEqual(october[8], 200)

    async def test_curve_comparison(self) -> None:
        """Align quarter hours, preserve gaps and give historical dates equal weight."""
        today = dt.date.today()
        base = dt.date(today.year - 1, today.month, 1)
        for day, samples in enumerate([[100, 300], [0], [300, 500, 700]]):
            start = energy.midnight(base + dt.timedelta(days=day))
            for i, watts in enumerate(samples):
                self.store.record(start + i * 5, watts)
        url = f"/api/compare?date={base}&reference="
        pair = (await self.client.get(url + str(base + dt.timedelta(days=1)))).json()
        self.assertEqual(len(pair["selected"]), 96)
        self.assertEqual(pair["selected"][:2], [200, None])
        self.assertEqual(pair["reference"][:2], [0, None])
        average = (await self.client.get(url + "average")).json()
        self.assertEqual(average["reference"][:2], [250, None])
        with patch.object(self.store, "quarter_hours", side_effect=AssertionError):
            self.assertEqual((await self.client.get(url + "average")).json(), average)
        for invalid in ("bad", "2000-01-01", "2999-01-01"):
            self.assertEqual((await self.client.get(url + invalid)).status_code, 400)
        self.assertEqual((await self.client.get("/api/compare?date=x&reference=average")).status_code, 400)

    async def test_chart(self) -> None:
        """Check sampling, cache reuse, fresh readings and full-resolution CSV output."""
        self.assertEqual((await self.client.get("/api/history")).json()["points"], [])
        self.assertEqual((await self.client.get("/api/history?hours=2")).status_code, 400)
        count = storage.DAY // inverter.POLL_SECONDS
        # Seed a full day in one transaction before the first chart request.
        with closing(storage.open_database(self.path)) as db, db:
            db.executemany(
                "INSERT INTO readings VALUES (?, ?)",
                (
                    (self.now - i * inverter.POLL_SECONDS, 1234 if i == 15000 else 100)
                    for i in range(count)
                ),
            )
        url = "/api/history?hours=24"
        result = (await self.client.get(url)).json()
        self.assertLessEqual(len(result["points"]), 1202)
        self.assertEqual(max(v for _, v in result["points"]), 1234)
        self.assertEqual(result["count"], count)
        with patch.object(reports, "chart_data", side_effect=AssertionError):
            self.assertEqual((await self.client.get(url)).json(), result)
        self.store.record(self.now + 5, 333)
        self.assertEqual((await self.client.get(url)).json()["points"][-1][1], 333)
        self.assertEqual(
            len((await self.client.get(url + "&format=csv")).content.splitlines()), count + 1
        )

    def test_reports_refresh_on_replacement_and_expiry(self) -> None:
        """Invalidate the cached chart even when the last timestamp is unchanged."""
        charts = reports.Reports(self.store)
        self.store.record(self.now, 123)
        self.assertEqual(json.loads(charts.recent_chart(1))["average"], 123)

        self.store.record(self.now, 456)
        self.assertEqual(json.loads(charts.recent_chart(1))["average"], 456)

        self.store.record(self.now + 1827 * storage.DAY, None)
        self.assertEqual(json.loads(charts.recent_chart(1))["points"], [])

    async def test_energy(self) -> None:
        """Cache completed days, invalidate corrected readings and enforce retention."""
        start = int(dt.datetime.combine(dt.date.today(), dt.time()).timestamp())
        ts = start - 90000
        self.store.record(ts, 1000)
        self.store.record(ts + 10, 1000)
        self.store.record(storage.retention_cutoff(self.now) - 5, 1000)
        self.store.record(storage.retention_cutoff(self.now), 1000)
        response = await self.client.get("/api/energy")
        self.assertEqual(response.status_code, 200)
        totals = response.json()
        iso = dt.date.fromtimestamp(ts).isoformat()
        for key in (iso, iso[:7], iso[:4]):
            self.assertEqual(totals[key]["covered"], 10)
            self.assertAlmostEqual(totals[key]["kwh"], 1000 * 10 / 3600000)
        self.assertEqual(sum(v["covered"] for k, v in totals.items() if len(k) == 10), 10)
        with patch.object(storage, "integrate", wraps=energy.integrate) as calculate:
            await self.client.get("/api/energy")
            self.assertLessEqual(calculate.call_count, 4)
        self.store.record(ts, 3000)
        totals = (await self.client.get("/api/energy")).json()
        self.assertAlmostEqual(totals[iso]["kwh"], 2000 * 10 / 3600000)

    async def test_calendar(self) -> None:
        """Keep historical calendar days separate from the rolling time window."""
        then = self.now - 200 * storage.DAY
        self.store.record(then, 567)
        self.store.record(self.now, 0)
        url = "/api/history?date=" + dt.date.fromtimestamp(then).isoformat()
        self.assertEqual((await self.client.get(url)).json()["points"], [[then, 567]])
        self.assertEqual((await self.client.get("/api/history?date=2001-01-01")).status_code, 400)
        self.assertEqual((await self.client.get("/api/history")).json()["points"], [[self.now, 0]])

    async def test_offline_transition(self) -> None:
        """Ensure a cached reading loses its live status after an outage."""
        self.store.record(self.now, 0)
        self.assertTrue((await self.client.get("/api/history")).json()["live"])
        with patch("time.time", return_value=self.now + 20):
            self.assertFalse((await self.client.get("/api/history")).json()["live"])

    async def test_separate_inverter_authentication(self) -> None:
        """Verify the collector uses the secret file and never returns its contents to visitors."""

        def respond(request: httpx.Request) -> httpx.Response:
            """Check the outgoing Basic credentials and supply a sample inverter status page."""
            self.assertEqual(
                base64.b64decode(request.headers["Authorization"].split()[1]),
                b"collector:test-only",
            )
            return httpx.Response(200, content=b'var webdata_now_p = "123";')

        secret = self.path.with_name("password")
        secret.write_text("test-only")
        with patch.dict(os.environ, INVERTER_PASSWORD_FILE=str(secret)):
            password = inverter.inverter_password()
        async with devices.client(
            auth=("collector", password), transport=httpx.MockTransport(respond)
        ) as client:
            self.assertEqual(await inverter.fetch_data(client), 123)
            self.assertFalse(client.follow_redirects)
        for route in ("/", "/api/history", "/api/history?format=csv"):
            page = await self.client.get(route)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(b"test-only", page.content)
            self.assertEqual((await self.client.post(route)).status_code, 405)

    async def test_legacy_rejects_unexpected_types(self) -> None:
        """Reject a legacy pickle containing an unapproved class."""
        path = self.path.with_suffix(".pkl")
        path.write_bytes(pickle.dumps(Path("unexpected")))
        with self.assertRaises(pickle.UnpicklingError):
            list(storage.legacy_rows(path, self.now))

    async def test_language_selection(self) -> None:
        """Check browser negotiation, explicit preferences, fallback and localized exports."""
        self.client.headers["Accept-Language"] = "fr, en;q=0.4, ca-AD;q=0.9"
        page = (await self.client.get("/")).text
        self.assertIn('<html lang="ca">', page)
        self.assertIn("Potència generada", page)
        self.assertIn("/static/manifest.webmanifest?lang=ca", page)
        manifest = (await self.client.get("/static/manifest.webmanifest?lang=ca")).json()
        self.assertEqual(manifest["description"], i18n.CATALOGS["ca"]["description"])
        csv = await self.client.get("/api/history?format=csv")
        self.assertTrue(csv.text.startswith("Hora (Europe/Madrid),Potència (W)"))
        self.client.cookies.set("__Host-solarview-language", "en")
        self.assertIn("Power generation", (await self.client.get("/")).text)
        self.client.cookies.set("__Host-solarview-language", "unknown")
        self.client.headers["Accept-Language"] = "fr, ca;q=0"
        self.assertIn('<html lang="en">', (await self.client.get("/")).text)

    def test_translation_catalogs(self) -> None:
        """Require complete translations and a time placeholder in every catalog."""
        for code, catalog in i18n.CATALOGS.items():
            with self.subTest(language=code):
                self.assertEqual(catalog.keys(), i18n.CATALOGS["en"].keys())
                self.assertTrue(all(catalog.values()))
                self.assertIn("{time}", catalog["updated"])

    async def test_retired_endpoints(self) -> None:
        """Authenticated requests to retired URLs should reach no handler."""
        for path in ("/currentPower", "/maxPowerLast12h", "/plot.png"):
            with self.subTest(path=path):
                self.assertEqual((await self.client.get(path)).status_code, 404)

    def test_asset_version(self) -> None:
        """Invalidate the entry point even when only an imported module or stylesheet changes."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "dashboard.js").write_text('import "./energy.js";')
            module = root / "energy.js"
            module.write_text("export const version = 1;")
            initial = solar.asset_prefix(root)
            self.assertEqual(initial, solar.asset_prefix(root))
            module.write_text("export const version = 2;")
            updated = solar.asset_prefix(root)
            self.assertNotEqual(initial, updated)
            (root / "dashboard.css").write_text("body { color: black }")
            self.assertNotEqual(updated, solar.asset_prefix(root))

    async def test_asset_urls(self) -> None:
        """Resolve the dashboard, energy module and styles under the same cache key."""
        html = (await self.client.get("/")).text
        prefix = solar.asset_prefix(solar.BASE / "static")
        self.assertIn(f'src="{prefix}/dashboard.js"', html)
        self.assertIn(f'href="{prefix}/dashboard.css"', html)
        for filename in ("dashboard.js", "energy.js", "insights.js", "dashboard.css", "solar.svg"):
            with self.subTest(filename=filename):
                response = await self.client.get(f"{prefix}/{filename}")
                self.assertEqual(response.status_code, 200)

    async def test_installable_dashboard(self) -> None:
        """Check the manifest, rounded icons, maskable icon and service worker type."""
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
                alpha = image.convert("RGBA").getchannel("A").getpixel((0, 0))
                self.assertEqual(alpha, 255 if icon.get("purpose") == "maskable" else 0)
        response = await self.client.get("/sw.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])

    async def test_lifespan(self) -> None:
        """Confirm shutdown closes the OIDC client and finishes the pending database write."""
        collected = asyncio.Event()

        async def sample(client: httpx.AsyncClient) -> int:
            """Verify the collector has an open client and supply a known reading in watts."""
            self.assertFalse(client.is_closed)
            collected.set()
            return 888

        with (
            patch.dict(
                os.environ,
                OIDC_BASE_URL="https://solar.example.org",
                OIDC_ISSUER="https://auth.example.org",
                OIDC_CLIENT_ID="solarview",
                OIDC_CLIENT_SECRET="test-only",
                INVERTER_USER="collector",
                INVERTER_PASSWORD="test-only",
            ),
            patch.object(solar, "DATA_FILE", self.path),
            patch.object(inverter, "fetch_data", sample),
        ):
            async with solar.lifespan(solar.app):
                await asyncio.wait_for(collected.wait(), 1)
                provider = solar.app.state.oidc.client
            self.assertTrue(provider.is_closed)
            self.assertEqual(self.store.recent(1)[0][1], 888)


if __name__ == "__main__":
    unittest.main()
