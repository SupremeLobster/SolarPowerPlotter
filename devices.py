"""Small bounded HTTP clients for the inverter and QTS."""
import asyncio
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx


def client(**kwargs):
    # Reuse TCP connections, never device cookies. QTS requests can belong to
    # different signed-in browsers even when they share a connection pool.
    return httpx.AsyncClient(
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        trust_env=False,
        follow_redirects=False,
        headers={"Accept-Encoding": "identity"},
        limits=httpx.Limits(max_connections=12, max_keepalive_connections=4,
                            keepalive_expiry=20),
        timeout=5,
        **kwargs,
    )


async def read(client, method, url, *, limit, **kwargs):
    # A total deadline also bounds responses that trickle in continuously.
    async with asyncio.timeout(5):
        async with client.stream(method, url, **kwargs) as response:
            if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("Unexpected device response")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("Device response too large")
                body.extend(chunk)
            return bytes(body)
