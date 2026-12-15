#!/usr/bin/env python
from pathlib import Path
import sqlite3
import datetime as dt
import io
import json
import os
import pickle
import re
import signal
import threading
import time

from flask import Flask, Response, abort, render_template, request
import requests
from waitress import serve

import qts

os.environ["TZ"] = "Europe/Madrid"
time.tzset()

app = Flask(__name__)
qts.protect(app)
DATA_FILE = Path(os.environ.get("DATA_FILE", "data.sqlite3")).with_suffix(".sqlite3")
POLL_SECONDS = 5
DAY = 24 * 3600
YEAR = 365 * DAY
url = os.getenv("INVERTER_URL", "http://inverter/status.html")
session = requests.Session()
session.trust_env = False
lock = threading.Lock()
plot_lock = threading.Lock()
stop = threading.Event()
cache = {}


@app.after_request
def response_headers(response):
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'none'"
    )
    if request.endpoint == "qts_login" and app.config["QTS_ORIGIN"]:
        response.headers["Content-Security-Policy"] += "; frame-src " + app.config["QTS_ORIGIN"]
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if not request.path.startswith("/static/"):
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
                    app.logger.exception("Could not import legacy readings")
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


def fetch_data():
    try:
        auth = (os.environ["INVERTER_USER"], inverter_password())
        with session.get(url, auth=auth, timeout=5, allow_redirects=False,
                         stream=True, headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                return None
            body = response.raw.read(512 * 1024)
        match = re.search(rb'var webdata_now_p = "([0-9]{1,9})";', body)
        if match:
            return int(match.group(1))
    except (requests.RequestException, ValueError):
        pass
    return None


def collect_readings():
    delay = POLL_SECONDS
    while not stop.is_set():
        watts = fetch_data()
        if watts is None and delay == POLL_SECONDS:
            app.logger.warning("Inverter unavailable, slowing down polling")
        delay = min(delay * 2, 60) if watts is None else POLL_SECONDS
        try:
            record(int(time.time()), watts)
        except sqlite3.Error:
            app.logger.exception("Could not save reading")
        stop.wait(delay)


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


@app.route("/api/history")
def history():
    hours = request.args.get("hours", 1, type=int)
    if hours not in (1, 6, 12, 24):
        abort(400)
    export = request.args.get("format") == "csv"
    day = request.args.get("date")
    now = int(time.time())
    if day:
        try:
            date = dt.date.fromisoformat(day)
        except ValueError:
            abort(400)
        if not dt.date.fromtimestamp(now - YEAR) <= date <= dt.date.today():
            abort(400)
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
                return Response(cache[key], mimetype="application/json")
            rows = recent_rows(hours)
    if export:
        def csv():
            yield "Time (Europe/Madrid),Power (W)\n"
            for t, v in rows:
                yield f"{dt.datetime.fromtimestamp(t).isoformat()},{v}\n"
        return Response(csv(), mimetype="text/csv", headers={
            "Content-Disposition": f"attachment; filename=solar-{day or str(hours) + 'h'}.csv"})

    body = chart_data(rows, start, end, live)
    with lock:
        if not day and last and latest() == last:
            cache[key] = body
    return Response(body, mimetype="application/json")


@app.route("/currentPower")
def current_power():
    with lock:
        row = latest()
        return str(row[1] if row else None)


@app.route("/maxPowerLast12h")
def get_max_power_last_12h():
    with lock:
        rows = recent_rows(12)
        if not rows:
            return "None W at None"
        t, watts = peak_12h(rows)
    return f"{watts} W at {dt.datetime.fromtimestamp(t)}"


@app.route("/plot.png")
def plot_png():
    # Only legacy PNG clients need to load the plotting libraries.
    with plot_lock:
        with lock:
            if "png" in cache:
                return Response(cache["png"], mimetype="image/png")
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
        return Response(image, mimetype="image/png")


@app.route("/")
def index():
    return render_template("index.html", qts_origin=app.config["QTS_ORIGIN"])


@app.get("/sw.js")
def service_worker():
    # Serving at the origin root gives the worker scope over the dashboard.
    return app.send_static_file("sw.js")


if __name__ == "__main__":
    if not os.getenv("INVERTER_USER") or not inverter_password():
        raise SystemExit("Set INVERTER_USER and INVERTER_PASSWORD for the collector")
    db = open_database(DATA_FILE)
    worker = threading.Thread(target=collect_readings, daemon=True)
    worker.start()

    def shutdown(*_):
        raise SystemExit

    signal.signal(signal.SIGTERM, shutdown)
    try:
        serve(app, port=5000, ident="SolarPowerPlotterWeb", connection_limit=64,
              max_request_header_size=16384, max_request_body_size=1024, channel_timeout=30)
    finally:
        stop.set()
        worker.join(timeout=7)
        with lock:
            db.close()
