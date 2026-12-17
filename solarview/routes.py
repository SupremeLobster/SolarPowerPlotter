"""Read-only FastAPI endpoints for power readings and exports."""

import datetime as dt
import time
from functools import partial

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from .energy import EnergyTotal, midnight
from .i18n import language
from .live import events
from .reports import Profile, Reports, chart_data, csv_rows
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


def chart_snapshot(request: Request, hours: int, day: str | None) -> str:
    """Read an authenticated chart snapshot in a worker thread."""
    reports: Reports = request.app.state.reports
    if not day:
        return reports.recent_chart(hours)
    start, end = day_window(day)
    earliest = retention_cutoff(int(time.time())) + 1
    rows = reports.store.between(max(start, earliest), end)
    return chart_data(rows, start, end, live=False)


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
    if not export:
        return Response(chart_snapshot(request, hours, day), media_type="application/json")
    if day:
        start, end = day_window(day)
        earliest = retention_cutoff(int(time.time())) + 1
        rows = reports.store.between(max(start, earliest), end)
    else:
        rows = reports.store.recent(hours)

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


@router.get("/api/live")
async def live(request: Request, hours: int = 1, date: str | None = None) -> StreamingResponse:
    """Stream a rolling range or a calendar day using the same snapshots as the history API."""
    if hours not in (1, 6, 12, 24):
        raise HTTPException(400)
    if date:
        day_window(date)
    return StreamingResponse(
        events(request, partial(chart_snapshot, request, hours, date)),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@router.get("/api/compare")
def compare(request: Request, date: str, reference: str) -> dict[str, Profile]:
    """Compare two retained dates or one date against its historical calendar month."""
    reports: Reports = request.app.state.reports
    day_window(date)
    selected = dt.date.fromisoformat(date)
    now = int(time.time())
    if reference == "average":
        baseline = reports.month_profile(selected, now)
    else:
        day_window(reference)
        baseline = reports.profile(dt.date.fromisoformat(reference), now)
    return {"selected": reports.profile(selected, now), "reference": baseline}
