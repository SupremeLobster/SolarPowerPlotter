"""Confidential OIDC client with one-use login challenges and server-side tokens."""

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
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from . import devices

SESSION = "__Host-solarview-session"
FLOW = "__Host-solarview-flow"
CALLBACK = "/auth/oidc/callback"
PUBLIC = {"/login", "/sw.js", "/auth/oidc/login", CALLBACK, "/auth/logout"}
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
    refresh: bool = False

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
        return cls(
            issuer, base, client_id, secret, os.getenv("OIDC_REFRESH", "false").lower() == "true"
        )


@dataclass(repr=False)
class Challenge:
    """Bind the callback to its originating browser for five minutes."""

    state: str = field(default_factory=secrets.token_urlsafe)
    nonce: str = field(default_factory=secrets.token_urlsafe)
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    deadline: float = field(default_factory=lambda: time.monotonic() + 300)


@dataclass(repr=False)
class Session:
    """Serialize refresh token rotation for concurrent requests from the same browser."""

    subject: str
    access: str
    expires: float
    refresh: str | None
    deadline: float = field(default_factory=lambda: time.monotonic() + 43200)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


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
    """Discover endpoints, verify identity and recheck access for each protected operation."""

    def __init__(self, config: Config, client: httpx.AsyncClient) -> None:
        """Share a bounded, cookie-free HTTP client across independent sessions."""
        self.config = config
        self.client = client
        self.sessions: dict[str, Session] = {}
        self.flows: dict[str, Challenge] = {}
        self.endpoints: dict[str, str] = {}

    async def document(self, url: str, **options: Unpack[devices.RequestOptions]) -> dict[str, Any]:
        """Read a size-limited provider response without following redirects."""
        raw = await devices.read(
            self.client, "POST" if "data" in options else "GET", url, limit=256 * 1024, **options
        )
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError("Invalid OIDC response")
        return data

    async def begin(self) -> RedirectResponse:
        """Discover the configured issuer and redirect with fresh state, nonce and S256 PKCE."""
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
        flow = Challenge()
        url = prepare_grant_uri(
            self.endpoints["authorization_endpoint"],
            cfg.client_id,
            "code",
            redirect_uri=cfg.base + CALLBACK,
            state=flow.state,
            nonce=flow.nonce,
            scope="openid profile" + (" offline_access" if cfg.refresh else ""),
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

    async def exchange(self, **data: str) -> tuple[str, float, str | None, dict[str, Any]]:
        """Authenticate the client with HTTP Basic and bound the access token lifetime."""
        cfg = self.config
        auth = httpx.BasicAuth(cfg.client_id, cfg.secret)
        token = await self.document(self.endpoints["token_endpoint"], data=data, auth=auth)
        if required(token, "token_type").lower() != "bearer":
            raise ValueError("Expected a bearer token")
        lifetime = int(token["expires_in"])
        if lifetime <= 0:
            raise ValueError("Expired access token")
        refresh = (
            required(token, "refresh_token") if cfg.refresh and "refresh_token" in token else None
        )
        return required(token, "access_token"), time.monotonic() + lifetime, refresh, token

    async def identity(self, token: dict[str, Any], nonce: str) -> str:
        """Verify the provider's RSA signature and authorization-code ID token claims."""
        jwks = await self.document(self.endpoints["jwks_uri"])
        keys = KeySet.import_key_set({"keys": jwks["keys"]})
        signed = jwt.decode(required(token, "id_token"), keys, algorithms=["RS256"])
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
        return required(claims, "sub")

    async def matches(self, session: Session) -> bool:
        """Require the same subject from UserInfo as the verified ID token."""
        info = await self.document(
            self.endpoints["userinfo_endpoint"],
            headers={"Authorization": "Bearer " + session.access},
        )
        return info.get("sub") == session.subject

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
        access, expires, refresh, token = await self.exchange(
            grant_type="authorization_code",
            code=params["code"],
            redirect_uri=self.config.base + CALLBACK,
            code_verifier=flow.verifier,
        )
        session = Session(await self.identity(token, flow.nonce), access, expires, refresh)
        if not await self.matches(session):
            raise ValueError("Subject mismatch")
        self.sessions.pop(request.cookies.get(SESSION, ""), None)
        response = RedirectResponse("/", 303)
        response.set_cookie(
            SESSION,
            remember(self.sessions, session),
            secure=True,
            httponly=True,
            samesite="lax",
            max_age=43200,
        )
        return response

    async def validate(self, handle: str) -> int:
        """Refresh on demand, distinguish outages from denials and honor concurrent logout."""
        session = self.sessions.get(handle)
        if not session:
            return 401
        async with session.lock:
            if self.sessions.get(handle) is not session or session.deadline <= time.monotonic():
                self.sessions.pop(handle, None)
                return 401
            try:
                if session.expires <= time.monotonic() + 10 and session.refresh:
                    access, expires, refresh, _ = await self.exchange(
                        grant_type="refresh_token", refresh_token=session.refresh
                    )
                    session.access, session.expires = access, expires
                    session.refresh = refresh or session.refresh
                if (
                    session.expires > time.monotonic()
                    and await self.matches(session)
                    and self.sessions.get(handle) is session
                    and min(session.expires, session.deadline) > time.monotonic()
                ):
                    return 200
            except devices.StatusError as exc:
                if exc.status not in (400, 401, 403):
                    return 503
            except FAILURES:
                return 503
            self.sessions.pop(handle, None)
            return 401


async def authorize(request: Request) -> Response | None:
    """Protect dashboard, API, CSV and SSE with the same server-side session."""
    path = request.url.path
    if path in PUBLIC or path.startswith("/static/"):
        return None
    provider: Provider = request.app.state.oidc
    status = await provider.validate(request.cookies.get(SESSION, ""))
    if status == 200:
        return None
    if path == "/" and status == 401:
        return RedirectResponse("/login", 302)
    return JSONResponse({"authenticated": False}, status_code=status)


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
