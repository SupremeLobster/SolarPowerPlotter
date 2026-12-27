"""Receive OpenID Connect Back-Channel Logout 1.0 notifications."""

import re
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs

from fastapi import Request
from joserfc import jwt

PATH = "/auth/oidc/backchannel-logout"
EVENT = "http://schemas.openid.net/event/backchannel-logout"
MAX_AGE = 300


async def read_token(request: Request) -> str:
    """Read one form-encoded logout token without trusting Content-Length or cookies."""
    media = request.headers.get("content-type", "").partition(";")[0]
    if media.strip().lower() != "application/x-www-form-urlencoded":
        raise ValueError("Expected form data")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 16384:
            raise ValueError("Oversized notification")
        body.extend(chunk)
    form = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=32)
    tokens = form.get("logout_token", [])
    if len(tokens) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}", tokens[0]):
        raise ValueError("Expected one signed logout token")
    return tokens[0]


@dataclass(frozen=True)
class Logout:
    """Validated session selector and bounded replay information for a single issuer."""

    sid: str | None
    subject: str | None
    jti: str
    until: float
    received: float = field(default_factory=time.monotonic)

    def matches(self, sid: str | None, subject: str) -> bool:
        """Match every identifier supplied by the issuer, including a device-specific sid."""
        return (self.sid is None or self.sid == sid) and (
            self.subject is None or self.subject == subject
        )


def validate(signed: jwt.Token, issuer: str, client_id: str) -> Logout:
    """Validate a signature-verified JWT specifically as a logout notification."""
    claims = signed.claims
    now = time.time()
    jwt.JWTClaimsRegistry(
        now=int(now),
        iss={"essential": True, "value": issuer},
        aud={"essential": True, "value": client_id},
        iat={"essential": True},
        exp={"essential": True},
        jti={"essential": True},
    ).validate(claims)
    events = claims.get("events")
    typ = signed.header.get("typ", "JWT")
    if (
        "nonce" in claims
        or not isinstance(events, dict)
        or not isinstance(events.get(EVENT), dict)
        or not ("sid" in claims or "sub" in claims)
        or not isinstance(typ, str)
        or typ.lower() not in ("jwt", "logout+jwt", "application/logout+jwt")
    ):
        raise ValueError("Invalid logout event")
    for name in ("sid", "sub", "jti"):
        if name in claims and (not isinstance(claims[name], str) or not claims[name].strip()):
            raise ValueError("Invalid logout identifier")
    issued, expires = claims["iat"], claims["exp"]
    if not (now - MAX_AGE < issued <= now < expires):
        raise ValueError("Invalid logout lifetime")
    return Logout(
        claims.get("sid"), claims.get("sub"), claims["jti"], min(expires, issued + MAX_AGE)
    )
