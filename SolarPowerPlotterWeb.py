#!/usr/bin/env python
import asyncio
from contextlib import asynccontextmanager
import datetime as dt
import io
import json
import logging
import os
from pathlib import Path
import pickle
import re
import sqlite3
import ssl
import threading
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import httpx
import uvicorn

import devices
import qts

os.environ["TZ"] = "Europe/Madrid"
time.tzset()

BASE = Path(__file__).resolve().parent
logger = logging.getLogger("uvicorn.error")
DATA_FILE = Path(os.environ.get("DATA_FILE", "data.sqlite3")).with_suffix(".sqlite3")
POLL_SECONDS = 5
DAY = 24 * 3600
YEAR = 365 * DAY
url = os.getenv("INVERTER_URL", "http://inverter/status.html")
lock = threading.Lock()
plot_lock = threading.Lock()
cache = {}


@asynccontextmanager
async def lifespan(app):
    global db
    user = os.getenv("INVERTER_USER")
    password = inverter_password()
    if not user or not password:
        raise RuntimeError("Set INVERTER_USER and INVERTER_PASSWORD for the collector")
    public = qts.origin(os.environ["QNAP_URL"])
    api = qts.origin(os.getenv("QNAP_API_URL") or public)
    app.state.qts_origin = public
    tls = ssl.create_default_context(cafile=os.getenv("QNAP_CA_CERT") or None)
    async with devices.client(base_url=api, verify=tls) as nas, devices.client(auth=(user, password)) as inverter:
        app.state.qts = nas
        cache.clear()
        db = await asyncio.to_thread(open_database, DATA_FILE)
        stop = asyncio.Event()
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(collect_readings(inverter, stop))
                try:
                    yield
                finally:
                    stop.set()
        finally:
            await asyncio.to_thread(db.close)
            app.state.qts = None


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=BASE / "templates")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
qts.protect(app, templates)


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


class LegacyReader(pickle.Unpickler):
    """Only datetime construction is needed by the old readings format."""

    def find_class(self, module, name):
        if (module, name) == ("datetime", "datetime"):
            return dt.datetime
        raise pickle.UnpicklingError("Unexpected type in legacy readings")


def legacy_rows(path, now):
    if path.is_symlink() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Invalid legacy file")
    with path.open("rb") as f:
        dates, values, *_ = LegacyReader(f).load()
    if not isinstance(dates, list) or not isinstance(values, list):
        raise ValueError("Invalid legacy records")
    for date, watts in zip(dates, values):
        if type(date) is dt.datetime and type(watts) is int and 0 <= watts < 10**9:
            timestamp = int(date.timestamp())
            if now - YEAR < timestamp <= now:
                yield timestamp, watts


def open_database(path):
    # All access to this connection after startup is serialized by lock.
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA wal_autocheckpoint=256")
    db.execute("PRAGMA journal_size_limit=1048576")
    db.execute("CREATE TABLE IF NOT EXISTS readings "
               "(ts INTEGER PRIMARY KEY, watts INTEGER NOT NULL)")
    now = int(time.time())
    with db:
        if not db.execute("PRAGMA user_version").fetchone()[0]:
            legacy = path.with_suffix(".pkl")
            if legacy.exists():
                try:
                    db.executemany("INSERT OR IGNORE INTO readings VALUES (?, ?)",
                                   legacy_rows(legacy, now))
                except (EOFError, ValueError, TypeError, OverflowError, pickle.UnpicklingError):
                    logger.exception("Could not import legacy readings")
            db.execute("PRAGMA user_version=1")
        db.execute("DELETE FROM readings WHERE ts <= ?", (now - YEAR,))
    return db


def record(timestamp, watts):
    # Also expire old samples during inverter outages.
    with lock, db:
        removed = db.execute("DELETE FROM readings WHERE ts <= ?", (timestamp - YEAR,))
        if watts is not None:
            db.execute("INSERT OR REPLACE INTO readings VALUES (?, ?)", (timestamp, watts))
        if watts is not None or removed.rowcount:
            cache.clear()


def latest():
    return db.execute("SELECT ts, watts FROM readings ORDER BY ts DESC LIMIT 1").fetchone()


def recent_rows(hours):
    last = latest()
    if not last:
        return []
    return db.execute("SELECT ts, watts FROM readings WHERE ts > ? ORDER BY ts",
                      (last[0] - hours * 3600,)).fetchall()


def peak_12h(rows):
    cutoff = rows[-1][0] - DAY / 2
    return max((row for row in reversed(rows) if row[0] > cutoff),
               key=lambda row: row[1])


def inverter_password():
    path = os.getenv("INVERTER_PASSWORD_FILE")
    if path:
        return Path(path).read_text().rstrip("\r\n")
    return os.getenv("INVERTER_PASSWORD", "")


async def fetch_data(inverter):
    try:
        body = await devices.read(inverter, "GET", url, limit=512 * 1024)
        match = re.search(rb'var webdata_now_p = "([0-9]{1,9})";', body)
        if match:
            return int(match.group(1))
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return None


async def collect_readings(inverter, stop):
    delay = POLL_SECONDS
    while not stop.is_set():
        watts = await fetch_data(inverter)
        if watts is None and delay == POLL_SECONDS:
            logger.warning("Inverter unavailable, slowing down polling")
        delay = min(delay * 2, 60) if watts is None else POLL_SECONDS
        try:
            await asyncio.to_thread(record, int(time.time()), watts)
        except sqlite3.Error:
            logger.exception("Could not save reading")
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass


def chart_data(rows, start, end, live):
    result = dict(start=start, end=end, points=[], live=live,
                  today=dt.date.today().isoformat(),
                  earliest=dt.date.fromtimestamp(time.time() - YEAR).isoformat())
    if rows:
        result["average"] = round(sum(v for _, v in rows) / len(rows))
        result["count"] = len(rows)
        # Keep local extrema and endpoints while limiting the chart payload.
        step = (len(rows) + 599) // 600
        samples = {rows[0], rows[-1]}
        for i in range(0, len(rows), step):
            group = rows[i:i + step]
            samples.add(min(group, key=lambda row: row[1]))
            samples.add(max(group, key=lambda row: row[1]))
        result["points"] = sorted(samples)
    return json.dumps(result, separators=(",", ":"))


@app.get("/api/history")
def history(request: Request):
    try:
        hours = int(request.query_params.get("hours", "1"))
    except ValueError:
        raise HTTPException(400) from None
    if hours not in (1, 6, 12, 24):
        raise HTTPException(400)
    export = request.query_params.get("format") == "csv"
    day = request.query_params.get("date")
    now = int(time.time())
    if day:
        try:
            date = dt.date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400)
        if not dt.date.fromtimestamp(now - YEAR) <= date <= dt.date.today():
            raise HTTPException(400)
        # Local midnight boundaries account for 23- and 25-hour days.
        start = int(dt.datetime.combine(date, dt.time()).timestamp())
        end = int(dt.datetime.combine(date + dt.timedelta(days=1), dt.time()).timestamp())
    with lock:
        last = latest()
        live = bool(last and not day and 0 <= now - last[0] < 15)
        key = (hours, live, dt.date.today())
        if day:
            rows = db.execute("SELECT ts, watts FROM readings WHERE ts >= ? AND ts < ? "
                              "ORDER BY ts", (max(start, now - YEAR + 1), end)).fetchall()
        else:
            end = last[0] if last else now
            start = end - hours * 3600
            if not export and key in cache:
                return Response(cache[key], media_type="application/json")
            rows = recent_rows(hours)
    if export:
        def csv():
            yield "Time (Europe/Madrid),Power (W)\n"
            # Send batches, avoiding an async thread handoff for each reading.
            for i in range(0, len(rows), 512):
                yield "".join(f"{dt.datetime.fromtimestamp(t).isoformat()},{v}\n"
                              for t, v in rows[i:i + 512])
        return StreamingResponse(csv(), media_type="text/csv", headers={
            "Content-Disposition": f"attachment; filename=solar-{day or str(hours) + 'h'}.csv"})

    body = chart_data(rows, start, end, live)
    with lock:
        if not day and last and latest() == last:
            cache[key] = body
    return Response(body, media_type="application/json")


@app.get("/currentPower", response_class=PlainTextResponse)
def current_power():
    with lock:
        row = latest()
        return str(row[1] if row else None)


@app.get("/maxPowerLast12h", response_class=PlainTextResponse)
def get_max_power_last_12h():
    with lock:
        rows = recent_rows(12)
        if not rows:
            return "None W at None"
        t, watts = peak_12h(rows)
    return f"{watts} W at {dt.datetime.fromtimestamp(t)}"


@app.get("/plot.png")
def plot_png():
    # Only legacy PNG clients need to load the plotting libraries.
    with plot_lock:
        with lock:
            if "png" in cache:
                return Response(cache["png"], media_type="image/png")
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg

        with lock:
            rows = recent_rows(24)
        fig = Figure(figsize=(16, 6))
        ax = fig.subplots()
        ax.set(title="Solar Power Generation", xlabel="Time (last 24 hours)", ylabel="Power (W)")
        ax.grid(True)
        if rows:
            ax.plot([dt.datetime.fromtimestamp(t) for t, _ in rows], [v for _, v in rows])
            t, v = peak_12h(rows)
            ax.plot(dt.datetime.fromtimestamp(t), v, "ro", label=f"Peak (12h): {v} W")
            ax.plot(dt.datetime.fromtimestamp(rows[-1][0]), rows[-1][1], "go",
                    label=f"Last: {rows[-1][1]} W")
            ax.legend()
            fig.autofmt_xdate()
        output = io.BytesIO()
        FigureCanvasAgg(fig).print_png(output)
        image = output.getvalue()
        with lock:
            if rows and latest() == rows[-1]:
                cache["png"] = image
        return Response(image, media_type="image/png")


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
