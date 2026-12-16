"""Read-only FastAPI endpoints for power readings and exports."""

import datetime as dt
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from .energy import EnergyTotal, midnight
from .i18n import language
from .reports import Reports, chart_data, csv_rows
from .storage import retention_cutoff

router = APIRouter()


def day_window(day: str) -> tuple[int, int]:
    """Validate a retained ISO date and return local midnight bounds, including DST changes."""
    try:
        date = dt.date.fromisoformat(day)
    except ValueError:
        raise HTTPException(400) from None
    if not dt.date.fromtimestamp(retention_cutoff(int(time.time()))) <= date <= dt.date.today():
        raise HTTPException(400)
    return midnight(date), midnight(date + dt.timedelta(days=1))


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
        earliest = retention_cutoff(int(time.time())) + 1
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


@router.get("/api/energy")
def energy(request: Request) -> dict[str, EnergyTotal]:
    """Supply daily, monthly and yearly estimates for the dashboard's calendar totals and breakdowns."""
    reports: Reports = request.app.state.reports
    return reports.energy(int(time.time()))
