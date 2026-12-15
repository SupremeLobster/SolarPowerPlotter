"""Validate the browser's QTS session without handling the user's password."""
import os
import re
import threading
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests
from urllib3.exceptions import HTTPError as TransportError
from flask import redirect, render_template, request

_local = threading.local()


def origin(value):
    # This value is both a credential destination and a CSP frame source.
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/?", value):
        raise ValueError("QTS requires an HTTPS origin without a path")
    url = urlsplit(value)
    if url.port == 0:
        raise ValueError("Invalid QTS port")
    return value.rstrip("/")


def validate(sid, api):
    """Return HTTP status only. Do not retain or log SIDs or QTS responses."""
    if not sid or len(sid) > 256 or not sid.isascii() or not sid.isprintable():
        return 401
    if not api:
        return 503
    if not hasattr(_local, "client"):
        _local.client = requests.Session()
        _local.client.trust_env = False
    client = _local.client
    try:
        # Keep connections warm for polling, but never share cookies between users.
        with client.post(api + "/cgi-bin/authLogin.cgi", data={"sid": sid},
                         allow_redirects=False, timeout=5, stream=True,
                         verify=os.getenv("QNAP_CA_CERT") or True,
                         headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code != 200:
                return 503
            limit = 1024 * 1024
            body = response.raw.read(limit + 1)
        if len(body) > limit or b"<!DOCTYPE" in body or b"\x00" in body:
            return 503
        root = ElementTree.fromstring(body)
        if root.tag != "QDocRoot" or len(root.findall("authPassed")) != 1:
            return 503
        if root.findtext("authPassed") != "1" or root.findtext("errorValue", "0") != "0":
            return 401
        if not root.findtext("username", "").strip():
            return 503
        return 200
    except (OSError, TransportError, ElementTree.ParseError, ValueError, LookupError):
        return 503
    finally:
        client.cookies.clear()


def protect(app):
    public = os.getenv("QNAP_URL", "")
    public = origin(public) if public else ""
    api = origin(os.getenv("QNAP_API_URL") or public) if public else ""
    app.config["QTS_ORIGIN"] = public

    @app.get("/login")
    def qts_login():
        if not public:
            return "QTS login is not configured.", 503
        return render_template("login.html", login_url=public + "/cgi-bin/login.html")

    @app.get("/auth/qts/status")
    def qts_status():
        # The request hook below already validated this session.
        return {"authenticated": True}

    @app.before_request
    def require_qts():
        # Only login and non-sensitive presentation resources are public.
        if request.endpoint in {"static", "service_worker", "qts_login", None}:
            return None
        status = validate(request.cookies.get("NAS_SID"), api)
        if status == 200:
            return None
        if request.endpoint == "index":
            return redirect("/login")
        return {"authenticated": False}, status
