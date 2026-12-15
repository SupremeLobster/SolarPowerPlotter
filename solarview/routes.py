"""Read-only FastAPI endpoints for power readings and exports."""

import datetime as dt
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response, StreamingResponse

from .reports import Reports, chart_data, csv_rows, peak_12h
from .storage import YEAR

router = APIRouter()


def day_window(day: str) -> tuple[int, int]:
    try:
        date = dt.date.fromisoformat(day)
    except ValueError:
        raise HTTPException(400) from None
    if not dt.date.fromtimestamp(time.time() - YEAR) <= date <= dt.date.today():
        raise HTTPException(400)
    # Local midnight boundaries account for 23- and 25-hour days.
    start = dt.datetime.combine(date, dt.time())
    end = start + dt.timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())


@router.get("/api/history")
def history(request: Request):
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
    return StreamingResponse(csv_rows(rows), media_type="text/csv", headers={
        "Content-Disposition": f"attachment; filename={filename}"})


@router.get("/currentPower", response_class=PlainTextResponse)
def current_power(request: Request):
    _, row = request.app.state.reports.store.snapshot()
    return str(row[1] if row else None)


@router.get("/maxPowerLast12h", response_class=PlainTextResponse)
def max_power_last_12h(request: Request):
    rows = request.app.state.reports.store.recent(12)
    if not rows:
        return "None W at None"
    t, watts = peak_12h(rows)
    return f"{watts} W at {dt.datetime.fromtimestamp(t)}"


@router.get("/plot.png")
def plot_png(request: Request):
    return Response(request.app.state.reports.plot(), media_type="image/png")
