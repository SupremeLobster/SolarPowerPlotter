#!/usr/bin/env python
"""Configure FastAPI, start the collector and serve Solarview."""

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import ssl
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import uvicorn

from solarview import devices, inverter, qts, routes
from solarview.reports import Reports
from solarview.storage import Readings

os.environ["TZ"] = "Europe/Madrid"
time.tzset()

BASE = Path(__file__).resolve().parent
DATA_FILE = Path(os.environ.get("DATA_FILE", "data.sqlite3")).with_suffix(".sqlite3")


@asynccontextmanager
async def lifespan(app: FastAPI):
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
        stop = asyncio.Event()
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(inverter.collect_readings(collector, store, stop))
                try:
                    yield
                finally:
                    stop.set()
        finally:
            await asyncio.to_thread(store.close)
            app.state.qts = None
            app.state.reports = None


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=BASE / "templates")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
qts.protect(app, templates)
app.include_router(routes.router)


@app.middleware("http")
async def protect_dashboard(request: Request, call_next):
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
def index(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.get("/sw.js")
async def service_worker():
    return FileResponse(BASE / "static" / "sw.js", media_type="text/javascript")


if __name__ == "__main__":
    # A single process owns the collector and the SQLite connection.
    uvicorn.run(app, host="0.0.0.0", port=5000, workers=1, access_log=False,
                server_header=False, limit_concurrency=64, ws="none")
