"""Validate the browser's QTS session without handling the user's password."""
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response

from . import devices

LOGOUT_COOKIE = "__Host-solarview-logout"
PUBLIC_PATHS = {"/login", "/sw.js", "/auth/qts/logout", "/auth/qts/resume"}


def origin(value):
    # This value is both a credential destination and a CSP frame source.
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/?", value):
        raise ValueError("QTS requires an HTTPS origin without a path")
    url = urlsplit(value)
    if url.port == 0:
        raise ValueError("Invalid QTS port")
    return value.rstrip("/")


async def validate(sid, client):
    """Return HTTP status only. Do not retain or log SIDs or QTS responses."""
    if not sid or len(sid) > 256 or not sid.isascii() or not sid.isprintable():
        return 401
    if not client:
        return 503
    try:
        body = await devices.read(client, "POST", "/cgi-bin/authLogin.cgi",
                                  data={"sid": sid}, limit=1024 * 1024)
        if b"<!DOCTYPE" in body or b"\x00" in body:
            return 503
        root = ElementTree.fromstring(body)
        if root.tag != "QDocRoot" or len(root.findall("authPassed")) != 1:
            return 503
        if root.findtext("authPassed") == "0":
            return 401
        if root.findtext("authPassed") != "1" or root.findtext("errorValue", "0") != "0":
            return 503
        if not root.findtext("username", "").strip():
            return 503
        return 200
    except (OSError, httpx.HTTPError, ElementTree.ParseError, ValueError, LookupError):
        return 503


async def revoke(sid, client):
    status = await validate(sid, client)
    if status != 200:
        return status == 401
    try:
        await devices.read(client, "POST", "/cgi-bin/authLogout.cgi",
                           data={"sid": sid, "logout": "1"}, limit=1024 * 1024,
                           headers={"Cookie": f"NAS_SID={sid}"})
    except (OSError, httpx.HTTPError, ValueError):
        return False
    return await validate(sid, client) == 401


async def authorize(request):
    if request.url.path in PUBLIC_PATHS or request.url.path.startswith("/static/"):
        return None
    status = 401
    if not request.cookies.get(LOGOUT_COOKIE):
        status = await validate(request.cookies.get("NAS_SID"), request.app.state.qts)
    if status == 200:
        return None
    if request.url.path == "/":
        return RedirectResponse("/login", status_code=302)
    return JSONResponse({"authenticated": False}, status_code=status)


def protect(app, templates):
    @app.get("/login")
    def qts_login(request: Request):
        public = app.state.qts_origin
        if not public:
            return PlainTextResponse("QTS login is not configured.", status_code=503)
        return templates.TemplateResponse(request, "login.html", {
            "login_url": public + "/cgi-bin/login.html",
            "logout": request.cookies.get(LOGOUT_COOKIE),
        })

    @app.post("/auth/qts/logout")
    async def qts_logout(request: Request):
        if request.headers.get("X-Solarview-Action") != "logout":
            return Response(status_code=403)
        done = await revoke(request.cookies.get("NAS_SID"), app.state.qts)
        response = JSONResponse({"logged_out": done}, status_code=200 if done else 503)
        # Keep remembered accounts from silently logging in again.
        response.set_cookie(LOGOUT_COOKIE, "done" if done else "retry",
                            secure=True, httponly=True, samesite="lax")
        if done:
            for name in ("NAS_SID", "NAS_USER", "qtoken", "qtoken_account", "remeber",
                         "nas_1_a", "nas_1_u"):
                response.delete_cookie(name, secure=True)
        return response

    @app.post("/auth/qts/resume")
    async def qts_resume(request: Request):
        if (request.headers.get("X-Solarview-Action") != "resume"
                or request.cookies.get(LOGOUT_COOKIE) != "done"):
            return Response(status_code=403)
        response = JSONResponse({"ok": True})
        response.delete_cookie(LOGOUT_COOKIE, secure=True, httponly=True)
        return response

    @app.get("/auth/qts/status")
    async def qts_status():
        return {"authenticated": True}
