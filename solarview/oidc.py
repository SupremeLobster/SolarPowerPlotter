"""Confidential OIDC client with one-use login challenges and independent server-side sessions."""

import asyncio
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self, Unpack
from urllib.parse import urlsplit

import httpx
from authlib.oauth2.rfc6749.parameters import prepare_grant_uri
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from authlib.oidc.core import CodeIDToken
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet

from . import backchannel, devices

SESSION_SECONDS = 12 * 60 * 60
SESSION = "__Host-solarview-session"
FLOW = "__Host-solarview-flow"
CALLBACK = "/auth/oidc/callback"
PUBLIC = {"/login", "/sw.js", "/auth/oidc/login", CALLBACK, "/auth/logout", backchannel.PATH}
FAILURES = (httpx.HTTPError, OSError, ValueError, TypeError, KeyError, JoseError, OverflowError)


def https(value: str) -> str:
    """Accept absolute HTTPS URLs without embedded credentials or ambiguous delimiters."""
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.port == 0
        or url.fragment
        or "\\" in value
        or not value.isprintable()
    ):
        raise ValueError("Expected an HTTPS URL")
    return value


@dataclass(frozen=True)
class Config:
    """Trusted configuration independent of reverse proxy headers."""

    issuer: str
    base: str
    client_id: str
    secret: str = field(repr=False)

    @classmethod
    def load(cls) -> Self:
        """Require one confidential client and a fixed public callback origin."""
        issuer = https(os.environ["OIDC_ISSUER"])
        base = https(os.environ["OIDC_BASE_URL"]).rstrip("/")
        path = os.getenv("OIDC_CLIENT_SECRET_FILE")
        secret = Path(path).read_text().strip() if path else os.getenv("OIDC_CLIENT_SECRET", "")
        client_id = os.environ["OIDC_CLIENT_ID"]
        if (
            urlsplit(issuer).query
            or urlsplit(base).query
            or urlsplit(base).path
            or not re.fullmatch(r"[A-Za-z0-9._~-]+", client_id)
            or not secret
        ):
            raise ValueError("Check OIDC_ISSUER, OIDC_BASE_URL and OIDC client credentials")
        return cls(issuer, base, client_id, secret)


@dataclass(repr=False)
class Challenge:
    """Bind the callback to its originating browser for five minutes."""

    state: str = field(default_factory=secrets.token_urlsafe)
    nonce: str = field(default_factory=secrets.token_urlsafe)
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    deadline: float = field(default_factory=lambda: time.monotonic() + 300)


@dataclass(repr=False)
class Session:
    """Keep only the verified identity and a fixed Solarview expiry after sign-in."""

    subject: str
    sid: str | None = None
    deadline: float = field(default_factory=lambda: time.monotonic() + SESSION_SECONDS)


def remember[T: (Session, Challenge)](entries: dict[str, T], value: T) -> str:
    """Expire old entries and bound each in-memory store independently."""
    now = time.monotonic()
    for key in list(entries):
        if entries[key].deadline <= now:
            del entries[key]
    if len(entries) >= 256:
        del entries[next(iter(entries))]
    handle = secrets.token_urlsafe(32)
    entries[handle] = value
    return handle


def required(data: dict[str, Any], name: str) -> str:
    """Reject missing or non-string protocol values."""
    value = data[name]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name)
    return value


class Provider:
    """Verify identity once at sign-in and manage independent local sessions."""

    def __init__(self, config: Config, client: httpx.AsyncClient) -> None:
        """Share a bounded, cookie-free HTTP client across independent sessions."""
        self.config = config
        self.client = client
        self.sessions: dict[str, Session] = {}
        self.flows: dict[str, Challenge] = {}
        self.endpoints: dict[str, str] = {}
        self.keys: KeySet | None = None
        self.key_time = -float("inf")
        self.key_retry = 0.0
        self.key_lock = asyncio.Lock()
        self.seen: dict[str, backchannel.Logout] = {}

    async def document(self, url: str, **options: Unpack[devices.RequestOptions]) -> dict[str, Any]:
        """Read a size-limited provider response without following redirects."""
        raw = await devices.read(
            self.client, "POST" if "data" in options else "GET", url, limit=256 * 1024, **options
        )
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError("Invalid OIDC response")
        return data

    async def discover(self) -> None:
        """Load endpoint addresses only from the configured issuer."""
        cfg = self.config
        if not self.endpoints:
            metadata = await self.document(
                cfg.issuer.rstrip("/") + "/.well-known/openid-configuration"
            )
            if metadata.get("issuer") != cfg.issuer:
                raise ValueError("Unexpected issuer")
            self.endpoints = {
                name: https(required(metadata, name))
                for name in (
                    "authorization_endpoint",
                    "token_endpoint",
                    "jwks_uri",
                    "userinfo_endpoint",
                )
            }

    async def begin(self) -> RedirectResponse:
        """Redirect with fresh state, nonce and S256 PKCE."""
        await self.discover()
        cfg = self.config
        flow = Challenge()
        url = prepare_grant_uri(
            self.endpoints["authorization_endpoint"],
            cfg.client_id,
            "code",
            redirect_uri=cfg.base + CALLBACK,
            state=flow.state,
            nonce=flow.nonce,
            scope="openid profile",
            code_challenge_method="S256",
            code_challenge=create_s256_code_challenge(flow.verifier),
        )
        response = RedirectResponse(url, 302)
        response.set_cookie(
            FLOW,
            remember(self.flows, flow),
            secure=True,
            httponly=True,
            samesite="lax",
            max_age=300,
        )
        return response

    async def signing_keys(self, max_age: int) -> KeySet:
        """Coalesce key downloads and throttle refreshes caused by unknown signing keys."""
        async with self.key_lock:
            if self.keys is None or time.monotonic() - self.key_time >= max_age:
                if time.monotonic() < self.key_retry:
                    raise OSError("Signing keys temporarily unavailable")
                try:
                    await self.discover()
                    jwks = await self.document(self.endpoints["jwks_uri"])
                    self.keys = KeySet.import_key_set({"keys": jwks["keys"]})
                except FAILURES as exc:
                    self.key_retry = time.monotonic() + 5
                    raise OSError("Signing keys temporarily unavailable") from exc
                self.key_time = time.monotonic()
            return self.keys

    async def verify(self, token: str) -> jwt.Token:
        """Accept only provider-signed RS256 tokens, allowing for signing key rotation."""
        keys = await self.signing_keys(300)
        try:
            return jwt.decode(token, keys, algorithms=["RS256"])
        except InvalidKeyIdError:
            updated = await self.signing_keys(10)
            if updated is keys:
                raise
            return jwt.decode(token, updated, algorithms=["RS256"])

    async def identity(self, token: dict[str, Any], nonce: str) -> Session:
        """Bind the local session to the subject and optional provider session ID."""
        signed = await self.verify(required(token, "id_token"))
        cfg = self.config
        claims = CodeIDToken(
            signed.claims,
            signed.header,
            {"iss": {"value": cfg.issuer}, "aud": {"value": cfg.client_id}},
            {"nonce": nonce, "client_id": cfg.client_id, "access_token": token["access_token"]},
        )
        claims.validate()
        if claims["aud"] not in (cfg.client_id, [cfg.client_id]):
            raise ValueError("Unexpected audience")
        if "events" in claims:
            raise ValueError("Expected an ID token")
        return Session(
            required(claims, "sub"), required(claims, "sid") if "sid" in claims else None
        )

    async def matches(self, subject: str, access: str) -> bool:
        """Require the same subject from UserInfo as the verified ID token."""
        info = await self.document(
            self.endpoints["userinfo_endpoint"],
            headers={"Authorization": "Bearer " + access},
        )
        return info.get("sub") == subject

    async def finish(self, request: Request) -> RedirectResponse:
        """Consume the login transaction once, validate tokens and rotate the session."""
        flow = self.flows.pop(request.cookies.get(FLOW, ""), None)
        params = request.query_params
        if (
            not flow
            or flow.deadline <= time.monotonic()
            or "error" in params
            or params.getlist("state") != [flow.state]
            or len(params.getlist("code")) != 1
            or not params["code"]
            or params.get("iss", self.config.issuer) != self.config.issuer
        ):
            raise ValueError("Invalid login response")
        started = time.monotonic()
        token = await self.document(
            self.endpoints["token_endpoint"],
            auth=httpx.BasicAuth(self.config.client_id, self.config.secret),
            data={
                "grant_type": "authorization_code",
                "code": params["code"],
                "redirect_uri": self.config.base + CALLBACK,
                "code_verifier": flow.verifier,
            },
        )
        if (
            required(token, "token_type").lower() != "bearer"
            or int(token.get("expires_in", 1)) <= 0
        ):
            raise ValueError("Invalid bearer token")
        session = await self.identity(token, flow.nonce)
        if not await self.matches(session.subject, required(token, "access_token")):
            raise ValueError("Subject mismatch")
        # A logout may have arrived while the code exchange or UserInfo was in flight.
        if any(
            event.received >= started and event.matches(session.sid, session.subject)
            for event in self.seen.values()
        ):
            raise ValueError("Session already revoked")
        self.sessions.pop(request.cookies.get(SESSION, ""), None)
        response = RedirectResponse("/", 303)
        response.set_cookie(
            SESSION,
            remember(self.sessions, session),
            secure=True,
            httponly=True,
            samesite="lax",
            max_age=SESSION_SECONDS,
        )
        return response

    def revoke(self, event: backchannel.Logout) -> bool:
        """Apply each notification once. A session-specific event never falls back to subject."""
        now = time.time()
        self.seen = {key: prior for key, prior in self.seen.items() if prior.until > now}
        if event.jti in self.seen:
            return False
        if len(self.seen) >= 1024:
            raise OverflowError("Logout replay cache full")
        self.seen[event.jti] = event
        matches = [
            handle
            for handle, session in self.sessions.items()
            if event.matches(session.sid, session.subject)
        ]
        for handle in matches:
            del self.sessions[handle]
        return bool(matches)

    def active(self, handle: str) -> bool:
        """Check the local deadline without contacting the identity provider."""
        session = self.sessions.get(handle)
        if session is None:
            return False
        if session.deadline <= time.monotonic():
            del self.sessions[handle]
            return False
        return True


async def authorize(request: Request) -> Response | None:
    """Protect dashboard, API, CSV and SSE with the same server-side session."""
    path = request.url.path
    if path in PUBLIC or path.startswith("/static/"):
        return None
    provider: Provider = request.app.state.oidc
    if provider.active(request.cookies.get(SESSION, "")):
        return None
    if path == "/":
        return RedirectResponse("/login", 302)
    return JSONResponse({"authenticated": False}, status_code=401)


def protect(app: FastAPI, templates: Jinja2Templates) -> None:
    """Register sign-in, callback and local session management."""

    @app.get("/login")
    def login(request: Request) -> Response:
        """Present an explicit sign-in action after logout or rejected authentication."""
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "failed": "failed" in request.query_params,
                "logout": "logout" in request.query_params,
            },
        )

    @app.get("/auth/oidc/login")
    async def begin(request: Request) -> Response:
        """Start the flow without exposing discovery errors or credentials."""
        try:
            return await request.app.state.oidc.begin()
        except FAILURES:
            return RedirectResponse("/login?failed", 303)

    @app.get(CALLBACK)
    async def callback(request: Request) -> Response:
        """Remove the short-lived browser cookie on both success and failure."""
        try:
            response = await request.app.state.oidc.finish(request)
        except FAILURES:
            response = RedirectResponse("/login?failed", 303)
        response.delete_cookie(FLOW, secure=True, httponly=True)
        return response

    @app.post(backchannel.PATH)
    async def backchannel_logout(request: Request) -> Response:
        """Authenticate the notification itself and wake streams after server-side logout."""
        provider: Provider = request.app.state.oidc
        try:
            signed = await provider.verify(await backchannel.read_token(request))
            event = backchannel.validate(signed, provider.config.issuer, provider.config.client_id)
            if provider.revoke(event):
                request.app.state.feed.notify()
        except (httpx.HTTPError, OSError, OverflowError):
            return Response(status_code=503)
        except FAILURES:
            return Response(status_code=400)
        return Response(status_code=200)

    @app.post("/auth/logout")
    async def logout(request: Request) -> Response:
        """End only this browser's Solarview session, keeping other SSO clients signed in."""
        if request.headers.get("X-Solarview-Action") != "logout":
            return Response(status_code=403)
        provider: Provider = request.app.state.oidc
        provider.sessions.pop(request.cookies.get(SESSION, ""), None)
        provider.flows.pop(request.cookies.get(FLOW, ""), None)
        response = JSONResponse({"logged_out": True})
        for name in (SESSION, FLOW):
            response.delete_cookie(name, secure=True, httponly=True)
        return response

    @app.get("/auth/status")
    async def status() -> dict[str, bool]:
        """Signal successful validation to reconnecting dashboards."""
        return {"authenticated": True}
