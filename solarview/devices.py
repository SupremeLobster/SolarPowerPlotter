"""Small bounded HTTP clients for the inverter and OIDC."""

import asyncio
from collections.abc import Mapping
from http.cookiejar import CookieJar, DefaultCookiePolicy
from ssl import SSLContext
from typing import Literal, TypedDict, Unpack

import httpx


class ClientOptions(TypedDict, total=False):
    """Connection options used by the inverter, OIDC and their test transports."""

    base_url: str
    verify: SSLContext | bool
    auth: tuple[str, str]
    transport: httpx.AsyncBaseTransport


def client(**kwargs: Unpack[ClientOptions]) -> httpx.AsyncClient:
    """Create a connection pool that never shares device cookies across users."""
    return httpx.AsyncClient(
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        trust_env=False,
        follow_redirects=False,
        headers={"Accept-Encoding": "identity"},
        limits=httpx.Limits(max_connections=12, max_keepalive_connections=4, keepalive_expiry=20),
        timeout=5,
        **kwargs,
    )


class StatusError(ValueError):
    """Report the status without retaining provider response content in the message."""

    def __init__(self, status: int) -> None:
        """Preserve the HTTP status for authentication decisions."""
        super().__init__("Unexpected HTTP status")
        self.status = status


class RequestOptions(TypedDict, total=False):
    """Form fields and headers for a single device request."""

    auth: httpx.BasicAuth
    data: dict[str, str]
    headers: Mapping[str, str]


async def read(
    client: httpx.AsyncClient,
    method: Literal["GET", "POST"],
    url: str,
    *,
    limit: int,
    **kwargs: Unpack[RequestOptions],
) -> bytes:
    """Read at most limit bytes within a five-second total deadline.

    Raise ValueError for a non-200, compressed or oversized response.
    Transport errors and timeouts propagate to the device-specific caller.
    """
    async with asyncio.timeout(5):
        async with client.stream(method, url, **kwargs) as response:
            if response.status_code != 200:
                raise StatusError(response.status_code)
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("Unexpected device response")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("Device response too large")
                body.extend(chunk)
            return bytes(body)
