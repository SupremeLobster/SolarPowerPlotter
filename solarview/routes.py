"""Read-only FastAPI endpoints for power readings and exports."""

import datetime as dt
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response, StreamingResponse

from .i18n import language
from .reports import Reports, chart_data, csv_rows, peak_12h
from .storage import YEAR

router = APIRouter()


def day_window(day: str) -> tuple[int, int]:
    """Validate a retained ISO date and return local midnight bounds, including DST changes."""
    try:
        date = dt.date.fromisoformat(day)
    except ValueError:
        raise HTTPException(400) from None
    if not dt.date.fromtimestamp(time.time() - YEAR) <= date <= dt.date.today():
        raise HTTPException(400)
    start = dt.datetime.combine(date, dt.time())
    end = start + dt.timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())


@router.get("/api/history")
def history(request: Request) -> Response:
    """Return chart JSON or stream all samples as CSV for the selected time window.

    An ISO date selects a Madrid calendar day. Otherwise hours selects a
    rolling 1, 6, 12 or 24 hour window ending at the latest sample.
    """
    reports: Reports = request.app.state.reports
    try:
        hours = int(request.query_params.get("hours", "1"))
    except ValueError:
        raise HTTPException(400) from None
    if hours not in (1, 6, 12, 24):
        raise HTTPException(400)

    export = request.query_params.get("format") == "csv"
    day = request.query_params.get("date")
    if day:
        start, end = day_window(day)
        earliest = int(time.time()) - YEAR + 1
        rows = reports.store.between(max(start, earliest), end)
        if not export:
            return Response(chart_data(rows, start, end, live=False), media_type="application/json")
    elif export:
        rows = reports.store.recent(hours)
    else:
        return Response(reports.recent_chart(hours), media_type="application/json")

    filename = f"solar-{day or str(hours) + 'h'}.csv"
    return StreamingResponse(
        csv_rows(rows, language(request)),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/currentPower", response_class=PlainTextResponse)
def current_power(request: Request) -> str:
    """Return the latest watt reading as plain text, or the literal None if empty."""
    _, row = request.app.state.reports.store.snapshot()
    return str(row[1] if row else None)


@router.get("/maxPowerLast12h", response_class=PlainTextResponse)
def max_power_last_12h(request: Request) -> str:
    """Return the 12-hour peak and its Madrid timestamp in the legacy text format."""
    rows = request.app.state.reports.store.recent(12)
    if not rows:
        return "None W at None"
    t, watts = peak_12h(rows)
    return f"{watts} W at {dt.datetime.fromtimestamp(t)}"


@router.get("/plot.png")
def plot_png(request: Request) -> Response:
    """Return the cached PNG for clients using the original plot endpoint."""
    return Response(request.app.state.reports.plot(language(request)), media_type="image/png")
