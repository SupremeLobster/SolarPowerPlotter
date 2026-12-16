#!/usr/bin/env python
"""Configure FastAPI, start the collector and serve Solarview."""

import asyncio
import hashlib
import os
import ssl
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import RequestResponseEndpoint

from solarview import devices, i18n, inverter, live, qts, routes
from solarview.reports import Reports
from solarview.storage import Readings

os.environ["TZ"] = "Europe/Madrid"
time.tzset()

BASE = Path(__file__).resolve().parent
DATA_FILE = Path(os.environ.get("DATA_FILE", "data.sqlite3")).with_suffix(".sqlite3")


def asset_prefix(directory: Path) -> str:
    """Version the entire module graph so relative imports use the same release as the HTML."""
    digest = hashlib.sha256()
    files = [
        *directory.glob("*.js"),
        *directory.glob("*.css"),
        *directory.glob("*.svg"),
        *directory.glob("locales/*.json"),
        *directory.parent.glob("templates/*.html"),
    ]
    for path in sorted(files):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return f"/static/{digest.hexdigest()[:16]}"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Start one collector and bind the shared clients and reports to the app.

    On shutdown, signal the collector and wait for its last write before
    closing SQLite and both HTTP clients.
    """
    user = os.getenv("INVERTER_USER")
    password = inverter.inverter_password()
    if not user or not password:
        raise RuntimeError("Set INVERTER_USER and INVERTER_PASSWORD for the collector")
    public = qts.origin(os.environ["QNAP_URL"])
    api = qts.origin(os.getenv("QNAP_API_URL") or public)
    app.state.qts_origin = public
    tls = ssl.create_default_context(cafile=os.getenv("QNAP_CA_CERT") or None)
    async with (
        devices.client(base_url=api, verify=tls) as nas,
        devices.client(auth=(user, password)) as collector,
    ):
        app.state.qts = nas
        store = await asyncio.to_thread(Readings, DATA_FILE)
        app.state.reports = Reports(store)
        feed = live.Feed()
        app.state.feed = feed
        stop = asyncio.Event()
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(inverter.collect_readings(collector, store, stop, feed.notify))
                try:
                    yield
                finally:
                    stop.set()
        finally:
            await asyncio.to_thread(store.close)
            app.state.qts = None
            app.state.reports = None


app = FastAPI(
    title="Solarview",
    version="3.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
templates = Jinja2Templates(directory=BASE / "templates", context_processors=[i18n.context])


@app.get("/static/manifest.webmanifest")
def manifest(lang: str = i18n.DEFAULT) -> JSONResponse:
    """Localize the public install description even when the browser omits cookies."""
    code = lang if lang in i18n.CATALOGS else i18n.DEFAULT
    return JSONResponse(
        {**i18n.MANIFEST, "lang": code, "description": i18n.CATALOGS[code]["description"]},
        media_type="application/manifest+json",
    )


# Keep stable paths for manifest icons and existing installations.
assets = asset_prefix(BASE / "static")
templates.env.globals["assets"] = assets
files = StaticFiles(directory=BASE / "static")
app.mount(assets, files, name="assets")
app.mount("/static", files, name="static")
qts.protect(app, templates)
app.include_router(routes.router)


@app.middleware("http")
async def protect_dashboard(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Check QTS access before dispatch and apply security headers to every response."""
    response = await qts.authorize(request)
    if response is None:
        response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'none'"
    )
    if request.url.path == "/login" and app.state.qts_origin:
        response.headers["Content-Security-Policy"] += "; frame-src " + app.state.qts_origin
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index(request: Request) -> Response:
    """Render the authenticated dashboard shell without embedding readings."""
    return templates.TemplateResponse(request, "index.html")


@app.get("/sw.js")
async def service_worker() -> FileResponse:
    """Serve the worker at the origin root so it can support offline navigation."""
    return FileResponse(BASE / "static" / "sw.js", media_type="text/javascript")


if __name__ == "__main__":
    # A single process owns the collector and the SQLite connection.
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=5000,
        workers=1,
        access_log=False,
        server_header=False,
        limit_concurrency=64,
        timeout_graceful_shutdown=5,
        ws="none",
    )
