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
from joserfc import jwt
from joserfc.jwk import RSAKey

import SolarPowerPlotterWeb as solar
from solarview import devices, oidc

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
        self.refreshes = 0
        self.key = KEY
        self.transport = devices.client(transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(self.transport.aclose)
        cfg = oidc.Config(ISSUER, BASE, "solarview", "test-only", True)
        self.provider = oidc.Provider(cfg, self.transport)
        self.enterContext(patch.object(solar.app.state, "oidc", self.provider, create=True))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=solar.app), base_url=BASE)
        self.addAsyncCleanup(self.client.aclose)

    def respond(self, request: httpx.Request) -> httpx.Response:
        """Enforce client authentication and issue signed codes and rotated tokens."""
        self.assertNotIn("cookie", request.headers)
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.metadata)
        if path == "/jwks":
            return httpx.Response(200, json={"keys": [KEY.as_dict(private=False)]})
        if path == "/userinfo":
            self.assertEqual(request.headers["authorization"], f"Bearer access-{self.refreshes}")
            return httpx.Response(self.status, json={"sub": self.subject})
        self.assertEqual(path, "/token")
        self.assertEqual(
            request.headers["authorization"],
            "Basic " + base64.b64encode(b"solarview:test-only").decode(),
        )
        form = parse_qs(request.content.decode())
        if form["grant_type"] == ["authorization_code"]:
            self.assertEqual(form["redirect_uri"], [BASE + oidc.CALLBACK])
            digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
            self.assertEqual(base64.urlsafe_b64encode(digest).decode().rstrip("="), self.challenge)
        else:
            self.assertEqual(form["refresh_token"], [f"refresh-{self.refreshes}"])
            self.refreshes += 1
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
                "access_token": f"access-{self.refreshes}",
                "refresh_token": f"refresh-{self.refreshes}",
            },
        )

    async def begin(self) -> str:
        """Follow the local sign-in and inspect the browser-facing request."""
        response = await self.client.get("/auth/oidc/login")
        url = urlsplit(response.headers["location"])
        self.assertEqual(url.hostname, "auth.example.org")
        params = parse_qs(url.query)
        self.assertEqual(params["scope"], ["openid profile offline_access"])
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
        self.assertNotIn("access-", response.headers["set-cookie"])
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

    async def test_refresh(self) -> None:
        """Serialize rotation and drop credentials on rejection, preserving them on outages."""
        key = await self.login()
        for n in (1, 2):
            self.provider.sessions[key].expires = 0
            replies = await asyncio.gather(*(self.client.get("/auth/status") for _ in range(3)))
            self.assertTrue(all(r.status_code == 200 for r in replies))
            self.assertEqual(self.refreshes, n)
        self.status = 503
        self.assertEqual((await self.client.get("/auth/status")).status_code, 503)
        self.status = 200
        self.assertEqual((await self.client.get("/auth/status")).status_code, 200)
        self.status = 401
        self.assertEqual((await self.client.get("/auth/status")).status_code, 401)
        self.assertNotIn(key, self.provider.sessions)

    async def test_session_limits(self) -> None:
        """End expired sessions and never substitute a different UserInfo identity."""
        for case in ("deadline", "expired", "subject"):
            key = await self.login()
            session = self.provider.sessions[key]
            if case == "deadline":
                session.deadline = 0
            elif case == "expired":
                session.refresh = None
                session.expires = 0
            else:
                self.subject = "bob"
            self.assertEqual(await self.provider.validate(key), 401)
            self.assertNotIn(key, self.provider.sessions)
        self.assertEqual(self.refreshes, 0)

    def test_configuration(self) -> None:
        """Require HTTPS and client credentials, ignoring the old NAS configuration."""
        config = {
            "OIDC_BASE_URL": BASE,
            "OIDC_ISSUER": ISSUER,
            "OIDC_CLIENT_ID": "solarview",
            "OIDC_CLIENT_SECRET": "test-only",
        }
        with patch.dict(os.environ, config, clear=True):
            self.assertFalse(oidc.Config.load().refresh)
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
        self.assertEqual(await self.provider.validate(key), 401)

    async def test_discovery(self) -> None:
        """Fail closed on mismatched discovery or a plaintext endpoint."""
        for name in ("issuer", "token_endpoint", "jwks_uri", "userinfo_endpoint"):
            with patch.dict(self.metadata, {name: "http://example.org"}):
                result = await self.client.get("/auth/oidc/login")
                self.assertEqual(result.headers["location"], "/login?failed")
