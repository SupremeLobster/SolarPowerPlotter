"""QTS authentication and session isolation tests."""

import asyncio
import unittest
from unittest.mock import patch

import httpx

import SolarPowerPlotterWeb as solar
from solarview import devices, qts

OK = b"<QDocRoot><authPassed>1</authPassed><username>solar</username></QDocRoot>"
DENIED = b"<QDocRoot><authPassed>0</authPassed></QDocRoot>"


class QTSTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the QTS middleware and session routes with a simulated NAS."""

    async def asyncSetUp(self) -> None:
        """Create isolated browser and NAS clients and record outbound QTS requests."""
        self.calls: list[httpx.Request] = []
        self.body = OK

        async def respond(request: httpx.Request) -> httpx.Response:
            """Simulate NAS validation, session revocation and an unwanted response cookie."""
            self.calls.append(request)
            if request.url.path == "/cgi-bin/authLogout.cgi":
                self.body = DENIED
            return httpx.Response(
                200, content=self.body, headers={"set-cookie": "NAS_SID=ignored; Path=/"}
            )

        self.nas = await self.enterAsyncContext(
            devices.client(
                base_url="https://internal.example.org", transport=httpx.MockTransport(respond)
            )
        )
        self.enterContext(patch.object(solar.app.state, "qts", self.nas, create=True))
        self.enterContext(
            patch.object(
                solar.app.state, "qts_origin", "https://solar.example.org:9443", create=True
            )
        )
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=solar.app), base_url="https://solar.example.org"
            )
        )

    async def test_signed_out(self) -> None:
        """Deny dashboard data without a session, ignoring user names and URL parameters."""
        self.client.cookies.set("NAS_USER", "admin")
        self.assertEqual((await self.client.get("/?sid=ignored")).headers["location"], "/login")
        for path in (
            "/api/history",
            "/api/live",
            "/api/energy",
            "/api/compare",
            "/api/history?format=csv",
            "/auth/qts/status",
            "/docs",
            "/openapi.json",
        ):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), {"authenticated": False})
                self.assertIn("no-store", response.headers["cache-control"])
        self.assertFalse(self.calls)

    async def test_per_request_validation(self) -> None:
        """Verify each request independently without replaying NAS response cookies."""
        self.client.cookies.set("NAS_SID", "test-session")
        self.assertIn("Power generation", (await self.client.get("/")).text)
        self.assertTrue((await self.client.get("/auth/qts/status")).json()["authenticated"])
        self.body = DENIED
        self.assertEqual((await self.client.get("/api/history")).status_code, 401)
        self.body = b"invalid"
        self.assertEqual((await self.client.get("/api/history?format=csv")).status_code, 503)
        self.assertEqual(len(self.calls), 4)
        for call in self.calls:
            self.assertEqual(str(call.url), "https://internal.example.org/cgi-bin/authLogin.cgi")
            self.assertEqual(call.content, b"sid=test-session")
            self.assertNotIn("cookie", call.headers)
        self.assertEqual(len(self.nas.cookies), 0)

    async def test_configuration(self) -> None:
        """Reject unsafe origins and fail closed when no QTS client is available."""
        for bad in (
            "http://example.org",
            "https://example.org/login",
            "https://user@host",
            "https://example.org; frame-src *",
            "https://example.org:70000",
        ):
            with self.assertRaises(ValueError):
                qts.origin(bad)
        self.assertEqual(await qts.validate("test-session", None), 503)

    async def test_login_and_distinct_api(self) -> None:
        """Expose only the public sign-in origin in HTML and frame policy."""
        login = await self.client.get("/login")
        self.assertIn("https://solar.example.org:9443/cgi-bin/login.html", login.text)
        self.assertNotIn("internal.example.org", login.text)
        self.assertIn(
            "frame-src https://solar.example.org:9443", login.headers["content-security-policy"]
        )

    async def test_validation(self) -> None:
        """Distinguish rejected sessions from invalid, oversized or unavailable NAS responses."""
        for body, expected in (
            (OK, 200),
            (OK.replace(b"<username>solar</username>", b""), 503),
            (DENIED, 401),
            (OK.replace(b"</QDocRoot>", b"<errorValue>1</errorValue></QDocRoot>"), 503),
            (OK.replace(b">1<", b">invalid<"), 503),
            (b"not XML", 503),
            (b"<html>Login</html>", 503),
            (b"x" * (1024 * 1024 + 1), 503),
        ):
            self.body = body
            self.assertEqual(await qts.validate("test-session", self.nas), expected)
        self.assertFalse(self.nas.follow_redirects)
        with patch.object(devices, "read", side_effect=httpx.ReadTimeout("timeout")):
            self.assertEqual(await qts.validate("test-session", self.nas), 503)

    async def test_concurrent_sessions(self) -> None:
        """Check that a slow rejected session does not block another user."""
        waiting, release = asyncio.Event(), asyncio.Event()

        async def respond(request: httpx.Request) -> httpx.Response:
            """Hold one session open while the other completes independently."""
            if request.content == b"sid=slow":
                waiting.set()
                await release.wait()
                return httpx.Response(200, content=DENIED)
            return httpx.Response(200, content=OK)

        async with devices.client(
            base_url="https://qts.example.org", transport=httpx.MockTransport(respond)
        ) as nas:
            solar.app.state.qts = nas
            slow = asyncio.create_task(
                self.client.get("/auth/qts/status", headers={"cookie": "NAS_SID=slow"})
            )
            try:
                await asyncio.wait_for(waiting.wait(), 1)
                other = await asyncio.wait_for(
                    self.client.get("/auth/qts/status", headers={"cookie": "NAS_SID=fast"}), 1
                )
                self.assertEqual(other.status_code, 200)
                self.assertFalse(slow.done())
            finally:
                release.set()
                self.assertEqual((await slow).status_code, 401)

    async def test_logout_requires_post_and_custom_header(self) -> None:
        """Reject logout by navigation and POST requests without the action header."""
        self.assertEqual((await self.client.get("/auth/qts/logout")).status_code, 405)
        self.assertEqual((await self.client.post("/auth/qts/logout")).status_code, 403)
        self.assertEqual((await self.client.post("/auth/qts/resume")).status_code, 403)

    async def test_logout_revocation_and_resume(self) -> None:
        """Verify revocation, cookie cleanup and explicit resumption of sign-in."""
        self.client.cookies.set("NAS_SID", "test-session", domain="solar.example.org")
        response = await self.client.post(
            "/auth/qts/logout", headers={"X-Solarview-Action": "logout"}
        )
        self.assertTrue(response.json()["logged_out"])
        self.assertEqual(self.calls[1].url.path, "/cgi-bin/authLogout.cgi")
        self.assertEqual(self.calls[1].content, b"sid=test-session&logout=1")
        self.assertIsNone(self.client.cookies.get("NAS_SID"))
        self.assertEqual(self.client.cookies.get(qts.LOGOUT_COOKIE), "done")
        self.body = OK
        self.client.cookies.set("NAS_SID", "new-session")
        self.assertEqual((await self.client.get("/")).headers["location"], "/login")
        await self.client.post("/auth/qts/resume", headers={"X-Solarview-Action": "resume"})
        self.assertEqual((await self.client.get("/")).status_code, 200)

    async def test_unconfirmed_logout_blocks_access(self) -> None:
        """Keep the browser locked when the NAS still accepts a session after logout."""
        self.client.cookies.set("NAS_SID", "test-session")
        with patch.object(qts, "validate", return_value=200):
            response = await self.client.post(
                "/auth/qts/logout", headers={"X-Solarview-Action": "logout"}
            )
            self.assertEqual(response.status_code, 503)
            self.assertEqual(self.client.cookies.get(qts.LOGOUT_COOKIE), "retry")
            response = await self.client.post(
                "/auth/qts/resume", headers={"X-Solarview-Action": "resume"}
            )
            self.assertEqual(response.status_code, 403)
            self.assertEqual((await self.client.get("/api/history")).status_code, 401)
