"""Read the inverter asynchronously and back off during outages."""

import asyncio
import logging
import os
from pathlib import Path
import re
import sqlite3
import time

import httpx

from . import devices
from .storage import Readings

logger = logging.getLogger("uvicorn.error")
POLL_SECONDS = 5
URL = os.getenv("INVERTER_URL", "http://inverter/status.html")


def inverter_password():
    path = os.getenv("INVERTER_PASSWORD_FILE")
    if path:
        return Path(path).read_text().rstrip("\r\n")
    return os.getenv("INVERTER_PASSWORD", "")


async def fetch_data(inverter):
    try:
        body = await devices.read(inverter, "GET", URL, limit=512 * 1024)
        match = re.search(rb'var webdata_now_p = "([0-9]{1,9})";', body)
        if match:
            return int(match.group(1))
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return None


async def collect_readings(inverter: httpx.AsyncClient, store: Readings, stop: asyncio.Event):
    delay = POLL_SECONDS
    while not stop.is_set():
        watts = await fetch_data(inverter)
        if watts is None and delay == POLL_SECONDS:
            logger.warning("Inverter unavailable, slowing down polling")
        delay = min(delay * 2, 60) if watts is None else POLL_SECONDS
        try:
            await asyncio.to_thread(store.record, int(time.time()), watts)
        except sqlite3.Error:
            logger.exception("Could not save reading")
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
