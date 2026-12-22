"""Serve only the compiled calendar bundle alongside the hosted API."""

import re
from pathlib import Path

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
# The API-only installation and Compose workers do not need a Node build.
bundle = StaticFiles(directory=_DIST) if (_DIST / "index.html").is_file() else None
_ASSET = re.compile(r"assets/[\w-][\w.,-]*\.(?:js|css|woff2|svg|png|webp|jpg)")


def prefers_html(headers: Headers) -> bool:
    """Only navigate to the UI on an explicit HTML request. Wildcards retain JSON."""
    quality = {"text/html": 0.0, "application/json": 0.0}
    for value in headers.getlist("accept"):
        for part in value.lower().split(","):
            media, *params = (item.strip() for item in part.split(";"))
            if media in quality:
                weight = next((p[2:] for p in params if p.startswith("q=")), "1")
                if re.fullmatch(r"(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)", weight):
                    quality[media] = max(quality[media], float(weight))
    return quality["text/html"] > quality["application/json"]


async def response(path: str, scope: Scope) -> Response:
    if bundle is None:
        raise HTTPException(404)
    name = "index.html" if path == "/app" else path.removeprefix("/app/")
    if name not in {"index.html", "favicon.svg"} and not _ASSET.fullmatch(name):
        raise HTTPException(404)

    # Vercel can give two different builds identical timestamps and index sizes.
    # A metadata-based 304 would keep the previous JS bundle on normal reloads.
    if name == "index.html":
        scope = {
            **scope,
            "headers": [
                (key, value)
                for key, value in scope["headers"]
                if key.lower() not in {b"if-none-match", b"if-modified-since"}
            ],
        }

    # Starlette checks the resolved file stays inside dist and handles HEAD.
    result = await bundle.get_response(name, scope)
    result.headers["X-Content-Type-Options"] = "nosniff"
    result.headers["Cache-Control"] = (
        "public, max-age=31536000, immutable" if name.startswith("assets/") else "no-cache"
    )
    if name == "index.html":
        result.headers["Cache-Control"] = "no-store"
        for header in ("ETag", "Last-Modified"):
            if header in result.headers:
                del result.headers[header]
        result.headers["Referrer-Policy"] = "no-referrer"
        result.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "font-src 'self' data:; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'"
        )
    return result
