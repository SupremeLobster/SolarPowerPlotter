"""OIDC browser flows against a simulated provider with real signed ID tokens."""

import asyncio
import base64
import hashlib
import os
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import Request
from joserfc import jwt
from joserfc.jwk import RSAKey

import SolarPowerPlotterWeb as solar
from solarview import backchannel, devices, live, oidc, reports

ISSUER = "https://auth.example.org"
BASE = "https://solar.example.org"
KEY = RSAKey.generate_key(2048, parameters={"kid": "signing"})


class OIDCTests(unittest.IsolatedAsyncioTestCase):
    """Verify state binding, PKCE, claim verification, session rotation and sign-out."""

    def setUp(self) -> None:
        """Create isolated clients with no real provider or NAS credentials."""
        self.metadata = {
            "issuer": ISSUER,
            "authorization_endpoint": ISSUER + "/authorize",
            "token_endpoint": ISSUER + "/token",
            "userinfo_endpoint": ISSUER + "/userinfo",
            "jwks_uri": ISSUER + "/jwks",
        }
        self.claims: dict[str, object] = {}
        self.subject = "alice"
        self.status = 200
        self.calls: list[str] = []
        self.key = KEY
        self.transport = devices.client(transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(self.transport.aclose)
        cfg = oidc.Config(ISSUER, BASE, "solarview", "test-only")
        self.provider = oidc.Provider(cfg, self.transport)
        self.enterContext(patch.object(solar.app.state, "oidc", self.provider, create=True))
        self.enterContext(patch.object(solar.app.state, "feed", live.Feed(), create=True))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=solar.app), base_url=BASE)
        self.addAsyncCleanup(self.client.aclose)

    def respond(self, request: httpx.Request) -> httpx.Response:
        """Enforce client authentication and issue signed ID tokens."""
        self.assertNotIn("cookie", request.headers)
        path = request.url.path
        self.calls.append(path)
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.metadata)
        if path == "/jwks":
            return httpx.Response(200, json={"keys": [KEY.as_dict(private=False)]})
        if path == "/userinfo":
            self.assertEqual(request.headers["authorization"], "Bearer access-secret")
            return httpx.Response(self.status, json={"sub": self.subject})
        self.assertEqual(path, "/token")
        self.assertEqual(
            request.headers["authorization"],
            "Basic " + base64.b64encode(b"solarview:test-only").decode(),
        )
        form = parse_qs(request.content.decode())
        self.assertEqual(form["grant_type"], ["authorization_code"])
        self.assertEqual(form["redirect_uri"], [BASE + oidc.CALLBACK])
        digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(digest).decode().rstrip("="), self.challenge)
        now = int(time.time())
        token = jwt.encode(
            {"alg": "RS256", "kid": "signing"},
            {
                "iss": ISSUER,
                "sub": "alice",
                "aud": "solarview",
                "iat": now,
                "exp": now + 300,
                "nonce": self.nonce,
                **self.claims,
            },
            self.key,
        )
        return httpx.Response(
            200,
            json={
                "id_token": token,
                "token_type": "Bearer",
                "expires_in": 300,
                "access_token": "access-secret",
            },
        )

    async def begin(self) -> str:
        """Follow the local sign-in and inspect the browser-facing request."""
        response = await self.client.get("/auth/oidc/login")
        url = urlsplit(response.headers["location"])
        self.assertEqual(url.hostname, "auth.example.org")
        params = parse_qs(url.query)
        self.assertEqual(params["scope"], ["openid profile"])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertEqual(params["response_type"], ["code"])
        self.assertNotIn("client_secret", params)
        self.assertNotIn("prompt", params)
        self.nonce = params["nonce"][0]
        self.challenge = params["code_challenge"][0]
        return oidc.CALLBACK + "?code=sample&state=" + params["state"][0]

    async def login(self) -> str:
        """Establish a session and ensure the cookie carries only an opaque handle."""
        response = await self.client.get(await self.begin())
        self.assertEqual(response.headers["location"], "/")
        for flag in ("Secure", "HttpOnly", "SameSite=lax", "Path=/"):
            self.assertIn(flag, response.headers["set-cookie"])
        self.assertNotIn("access-secret", response.headers["set-cookie"])
        return self.client.cookies[oidc.SESSION]

    async def test_access(self) -> None:
        """A NAS cookie alone cannot access any dashboard data."""
        self.client.cookies.set("NAS_SID", "ignored")
        self.assertEqual((await self.client.get("/")).headers["location"], "/login")
        self.assertNotIn("iframe", (await self.client.get("/login")).text)
        for path in (
            "/api/live",
            "/api/history",
            "/api/history?format=csv",
            "/api/energy",
            "/api/compare",
            "/auth/status",
        ):
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["cache-control"], "no-store")
        await self.login()
        self.assertEqual((await self.client.get("/")).status_code, 200)
        self.assertEqual((await self.client.get("/auth/qts/status")).status_code, 404)

    async def test_flow(self) -> None:
        """Reject wrong, unbound, expired and replayed login challenges."""
        for case in ("state", "expired", "cookie", "issuer", "denied", "duplicate"):
            url = await self.begin()
            handle = self.client.cookies[oidc.FLOW]
            if case == "expired":
                self.provider.flows[handle].deadline = 0
            elif case == "cookie":
                self.client.cookies.clear()
            else:
                url += {
                    "state": "x",
                    "issuer": "&iss=bad",
                    "denied": "&error=denied",
                    "duplicate": "&code=other",
                }[case]
            self.assertEqual((await self.client.get(url)).headers["location"], "/login?failed")
            self.assertFalse(self.provider.sessions)
        url = await self.begin()
        handle = self.client.cookies[oidc.FLOW]
        await self.client.get(url)
        self.client.cookies.set(oidc.FLOW, handle)
        self.assertEqual((await self.client.get(url)).headers["location"], "/login?failed")

    async def test_claims(self) -> None:
        """Reject a wrong signature, invalid claims and a mismatched UserInfo subject."""
        for claims in (
            {"iss": "wrong"},
            {"aud": "wrong"},
            {"exp": 1},
            {"nonce": "wrong"},
            {"azp": "other"},
            {"iat": time.time() + 300},
        ):
            self.claims = dict(claims)
            response = await self.client.get(await self.begin())
            self.assertEqual(response.headers["location"], "/login?failed")
        self.claims = {}
        self.key = RSAKey.generate_key(2048, parameters={"kid": "signing"})
        self.assertEqual(
            (await self.client.get(await self.begin())).headers["location"], "/login?failed"
        )
        self.key = KEY
        self.subject = "bob"
        self.assertEqual(
            (await self.client.get(await self.begin())).headers["location"], "/login?failed"
        )
        self.assertFalse(self.provider.sessions)

    async def test_independent_session(self) -> None:
        """Provider logout, token expiry and provider downtime cannot end an active session."""
        key = await self.login()
        self.assertEqual(self.calls.count("/userinfo"), 1)
        self.calls.clear()
        session = self.provider.sessions[key]
        self.assertEqual(set(vars(session)), {"subject", "sid", "deadline"})
        deadline = session.deadline
        for status in (401, 503):
            self.status = status
            with patch("solarview.oidc.time", monotonic=lambda: deadline - 1):
                for path in ("/", "/auth/status"):
                    self.assertEqual((await self.client.get(path)).status_code, 200)
            self.assertEqual(session.deadline, deadline)
        self.assertEqual(self.calls, [])

    async def test_session_limits(self) -> None:
        """A local deadline still denies requests even when the provider remains available."""
        key = await self.login()
        self.provider.sessions[key].deadline = 0
        self.assertEqual((await self.client.get("/auth/status")).status_code, 401)
        self.assertNotIn(key, self.provider.sessions)
        self.assertEqual((await self.client.get("/")).headers["location"], "/login")

    async def test_userinfo_required_at_login(self) -> None:
        """Only issue a local session after successful provider validation."""
        for status in (401, 503):
            self.status = status
            result = await self.client.get(await self.begin())
            self.assertEqual(result.headers["location"], "/login?failed")
            self.assertFalse(self.provider.sessions)

    def test_configuration(self) -> None:
        """Require HTTPS and client credentials, ignoring the old NAS configuration."""
        config = {
            "OIDC_BASE_URL": BASE,
            "OIDC_ISSUER": ISSUER,
            "OIDC_CLIENT_ID": "solarview",
            "OIDC_CLIENT_SECRET": "test-only",
        }
        with patch.dict(os.environ, config, clear=True):
            self.assertEqual(oidc.Config.load().issuer, ISSUER)
            for name, value in (
                ("OIDC_BASE_URL", BASE + "/path"),
                ("OIDC_ISSUER", "http://auth.example.org"),
                ("OIDC_CLIENT_SECRET", ""),
                ("OIDC_CLIENT_ID", ""),
            ):
                with patch.dict(os.environ, {name: value}), self.assertRaises(ValueError):
                    oidc.Config.load()

    async def test_logout(self) -> None:
        """Logout invalidates a copied cookie even while the provider is unavailable."""
        key = await self.login()
        self.status = 503
        self.assertEqual((await self.client.post("/auth/logout")).status_code, 403)
        response = await self.client.post("/auth/logout", headers={"X-Solarview-Action": "logout"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(oidc.SESSION, self.client.cookies)
        self.assertFalse(self.provider.active(key))

    async def test_discovery(self) -> None:
        """Fail closed on mismatched discovery or a plaintext endpoint."""
        for name in ("issuer", "token_endpoint", "jwks_uri", "userinfo_endpoint"):
            with patch.dict(self.metadata, {name: "http://example.org"}):
                result = await self.client.get("/auth/oidc/login")
                self.assertEqual(result.headers["location"], "/login?failed")

    def notification(self, **overrides: object) -> str:
        """Sign a session-specific test notification with optional claim overrides."""
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": "solarview",
            "iat": now,
            "exp": now + 120,
            "events": {backchannel.EVENT: {}},
            "jti": "notice-1",
            "sid": "device-a",
            **overrides,
        }
        return jwt.encode({"alg": "RS256", "kid": "signing", "typ": "logout+jwt"}, claims, self.key)

    async def deliver(self, token: str) -> httpx.Response:
        """Send a form POST without the dashboard browser's cookie."""
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=solar.app), base_url=BASE
        ) as sender:
            return await sender.post(
                backchannel.PATH, data={"logout_token": token, "extra": "ignored"}
            )

    async def test_device_logout(self) -> None:
        """A verified sid revokes just that device and promptly closes its existing SSE stream."""
        self.claims = {"sid": "device-a"}
        handle = await self.login()
        self.assertEqual(self.provider.sessions[handle].sid, "device-a")
        other = oidc.remember(self.provider.sessions, oidc.Session("alice", "device-b"))
        request = Request(
            {
                "type": "http",
                "app": solar.app,
                "path": "/api/live",
                "headers": [(b"cookie", f"{oidc.SESSION}={handle}".encode())],
            }
        )
        stream = live.events(request, lambda: reports.chart_data([], 0, 10, False))
        self.assertTrue((await anext(stream)).startswith("data:"))
        token = self.notification(sub="alice")
        self.assertEqual((await self.deliver(token)).status_code, 200)
        self.assertIn("event: expired", await asyncio.wait_for(anext(stream), 1))
        await stream.aclose()
        self.assertEqual((await self.client.get("/api/history")).status_code, 401)
        self.assertTrue(self.provider.active(other))
        self.assertEqual((await self.deliver(token)).status_code, 200)
        self.assertEqual(self.calls.count("/jwks"), 1)

    async def test_logout_during_sign_in(self) -> None:
        """A callback cannot restore a session revoked while UserInfo was in flight."""
        self.claims = {"sid": "device-a"}
        url = await self.begin()

        async def revoke_during_check(subject: str, access: str) -> bool:
            """Deliver a real signed event at the final network boundary of sign-in."""
            self.assertEqual((await self.deliver(self.notification())).status_code, 200)
            return True

        with patch.object(self.provider, "matches", revoke_during_check):
            self.assertEqual((await self.client.get(url)).headers["location"], "/login?failed")
        self.assertFalse(self.provider.sessions)

    async def test_logout_scope(self) -> None:
        """Honor sid alone, require both selectors when present and never broaden a mismatch."""
        self.claims = {"sid": "device-a"}
        handle = await self.login()
        for i, overrides in enumerate([{"sub": "bob"}, {"sid": "unknown", "sub": "alice"}]):
            result = await self.deliver(self.notification(jti=str(i), **overrides))
            self.assertEqual(result.status_code, 200)
            self.assertTrue(self.provider.active(handle))
        self.assertEqual((await self.deliver(self.notification())).status_code, 200)
        self.assertFalse(self.provider.active(handle))

    async def test_subject_logout(self) -> None:
        """An issuer-wide subject logout includes sessions without sid and is idempotent."""
        handle = await self.login()
        second = oidc.remember(self.provider.sessions, oidc.Session("alice", "device-b"))
        other = oidc.remember(self.provider.sessions, oidc.Session("bob", "device-c"))
        now = int(time.time())
        token = jwt.encode(
            {"alg": "RS256", "kid": "signing"},
            {
                "iss": ISSUER,
                "aud": ["solarview"],
                "iat": now,
                "exp": now + 120,
                "jti": "subject",
                "events": {backchannel.EVENT: {}},
                "sub": "alice",
            },
            KEY,
        )
        self.assertEqual((await self.deliver(token)).status_code, 200)
        self.assertFalse(self.provider.active(handle))
        self.assertFalse(self.provider.active(second))
        self.assertTrue(self.provider.active(other))
        fresh = await self.login()
        self.assertEqual((await self.deliver(token)).status_code, 200)
        self.assertTrue(self.provider.active(fresh))

    async def test_reject_logout(self) -> None:
        """Reject forged or malformed deliveries and keep the authenticated browser intact."""
        self.claims = {"sid": "device-a"}
        handle = await self.login()
        now = int(time.time())
        for claims in [
            {"iss": "https://other.example.org"},
            {"aud": "koffan"},
            {"iat": now + 60},
            {"exp": now - 1},
            {"iat": now - 600},
            {"nonce": "not-allowed"},
            {"events": {}},
            {"events": {backchannel.EVENT: True}},
            {"sid": ""},
            {"sid": None},
            {"jti": ""},
            {"sub": 42},
            {"events": "invalid"},
        ]:
            with self.subTest(claims=claims):
                self.assertEqual((await self.deliver(self.notification(**claims))).status_code, 400)
        self.key = RSAKey.generate_key(2048, parameters={"kid": "signing"})
        self.assertEqual((await self.deliver(self.notification())).status_code, 400)
        self.assertEqual((await self.client.post(backchannel.PATH, json={})).status_code, 400)
        self.assertEqual((await self.deliver("a" * 17000)).status_code, 400)
        self.assertEqual((await self.client.get(backchannel.PATH)).status_code, 405)
        self.assertTrue(self.provider.active(handle))
