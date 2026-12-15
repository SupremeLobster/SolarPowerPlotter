"""Load Solarview translations once and select a language for each browser."""

import json
from pathlib import Path

from fastapi import Request

STATIC = Path(__file__).resolve().parent.parent / "static"
CATALOGS: dict[str, dict[str, str]] = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((STATIC / "locales").glob("*.json"))
}
DEFAULT = "en"
LANGUAGES = {code: catalog["name"] for code, catalog in CATALOGS.items()}
MANIFEST = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))


def language(request: Request) -> str:
    """Prefer a saved choice, then match browser preferences by quality and primary language."""
    saved = request.cookies.get("__Host-solarview-language")
    if saved and saved in CATALOGS:
        return saved
    best, quality = DEFAULT, 0.0
    for item in request.headers.get("accept-language", "").lower().split(","):
        tag, _, weight = item.strip().partition(";")
        try:
            score = float(weight.strip().removeprefix("q=")) if weight else 1.0
        except ValueError:
            continue
        code = tag.strip().split("-")[0]
        if code in CATALOGS and quality < score <= 1:
            best, quality = code, score
    return best


def context(request: Request) -> dict[str, object]:
    """Supply the same catalog to Jinja and the page's JavaScript module."""
    code = language(request)
    return {"lang": code, "languages": LANGUAGES, "t": CATALOGS[code]}
