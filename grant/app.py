"""Grant HTTP boundary. The product API, not its UI, authorizes every operation."""

from __future__ import annotations

import json
import logging
import threading
from contextlib import asynccontextmanager
from http import HTTPStatus
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from . import __version__
from .auth import Auth
from .config import Settings
from .configuration_portability_v2 import MAX_PACKAGE_BYTES
from .core import Core
from .db import Database
from .errors import GrantError
from .limits import CALLER_REQUESTS_PER_MINUTE, Places, RequestCounter
from .management_access import client_address
from .transport import Worker

INSTALLATION_REQUESTS_PER_MINUTE = 6000
PACKAGE_PATHS = ("/api/v1/admin/configuration/preview-v2", "/api/v1/admin/configuration/import-v2")


def request_limits(request: Request, settings: Settings) -> list[tuple[str, int, int]]:
    """Limit each caller separately, although all arrive from the same proxy.

    A verified client address identifies the caller. Without one, the presented
    credential does, and a shared limit stops callers who keep inventing new ones.
    """
    if address := client_address(request, settings):
        return [(f"http:{address}", CALLER_REQUESTS_PER_MINUTE, 60)]
    credential = request.headers.get("authorization") or request.cookies.get("grant_session", "")
    return [
        (f"http-credential:{credential}", CALLER_REQUESTS_PER_MINUTE, 60),
        ("http-installation", INSTALLATION_REQUESTS_PER_MINUTE, 60),
    ]


def unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _wants_problem_details(accept: str) -> bool:
    """Require explicit opt-in; wildcards and q=0 preserve legacy errors."""
    for option in accept[:2048].split(","):
        media, *parameters = option.strip().lower().split(";")
        if media.strip() != "application/problem+json":
            continue
        weight = 1.0
        for param in parameters:
            key, _, value = param.strip().partition("=")
            if key == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        if 0 < weight <= 1:
            return True
    return False


def _error_response(request: Request, status: int, error: dict) -> JSONResponse:
    if not _wants_problem_details(request.headers.get("accept", "")):
        return JSONResponse({"error": error}, status_code=status)
    try:
        title = HTTPStatus(status).phrase
    except ValueError:
        title = "Request Failed"
    return JSONResponse(
        {
            "type": "about:blank", "title": title, "status": status,
            **error,
        },
        status_code=status,
        media_type="application/problem+json",
        headers={"Vary": "Accept"},
    )


def create_app(settings: Settings) -> FastAPI:
    db = Database(settings.database)
    auth, core, worker = Auth(db, settings), Core(db, settings), Worker(db, settings)
    stop, counter, places = threading.Event(), RequestCounter(), Places()

    def worker_loop():
        while not stop.is_set():
            try:
                if worker.tick(limit=5) == 5:
                    continue  # More may be waiting; a full batch needs no pause.
            except Exception as exc:  # noqa: BLE001 - isolate worker failures; never log secret values
                logging.getLogger("grant").error("Worker cycle: %s", type(exc).__name__)
            stop.wait(1)

    @asynccontextmanager
    async def lifespan(app):
        with db.kept_open():
            async with running():
                yield

    @asynccontextmanager
    async def running():
        thread = None
        if settings.worker_enabled:
            thread = threading.Thread(target=worker_loop, name="grant-outbox", daemon=True)
            thread.start()
        yield
        stop.set()
        if thread:
            thread.join(timeout=12)

    app = FastAPI(
        title="DataRelay Grant",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.db, app.state.auth, app.state.core, app.state.worker = db, auth, core, worker
    app.state.settings = settings

    @app.exception_handler(GrantError)
    async def grant_error(request: Request, exc: GrantError):
        category = {
            401: "unauthenticated",
            403: "forbidden",
            409: "conflict",
            422: "validation",
            429: "unavailable",
            503: "unavailable",
        }.get(exc.status, "failed")
        return _error_response(
            request, exc.status, {"code": exc.code, "category": category}
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return _error_response(
            request, 422,
            {
                "code": "INVALID_INPUT",
                "category": "validation",
                "fields": [".".join(map(str, e["loc"])) for e in exc.errors()],
            },
        )

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        try:
            if request.url.path.startswith("/api/"):
                if request.headers.get("host", "") != urlsplit(settings.origin).netloc:
                    raise GrantError("UNTRUSTED_HOST", 400)
                if request.method not in ("GET", "HEAD", "OPTIONS"):
                    if request.headers.get("origin") not in (None, settings.origin):
                        raise GrantError("CROSS_ORIGIN_REJECTED", 403)
                    allowed = settings.max_body_bytes
                    if request.url.path in PACKAGE_PATHS:
                        allowed = max(allowed, MAX_PACKAGE_BYTES + 100_000)  # The package and its mappings
                    length = request.headers.get("content-length")
                    if length and (not length.isdigit() or int(length) > allowed):
                        raise GrantError("BODY_TOO_LARGE", 413)
                    chunks, size = [], 0
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > allowed:
                            raise GrantError("BODY_TOO_LARGE", 413)
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    request._body = body
                    if body:
                        if (
                            request.headers.get("content-type", "").split(";")[0]
                            != "application/json"
                        ):
                            raise GrantError("JSON_REQUIRED", 415)
                        try:
                            json.loads(body, object_pairs_hook=unique_object)
                        except (ValueError, RecursionError, UnicodeError) as exc:
                            raise GrantError("INVALID_JSON", 422) from exc
                if (
                    request.url.path != "/api/v1/auth/login"
                    and not (
                        request.method in ("GET", "HEAD")
                        and request.url.path.startswith("/api/v1/decision-intents/")
                    )
                ):
                    counter.check(request_limits(request, settings))
                async with places.taken(request.method, request.url.path):
                    response = await call_next(request)
            else:
                response = await call_next(request)
        except GrantError as exc:
            response = await grant_error(request, exc)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        return response

    from .routes import register

    register(app)

    @app.get("/{path:path}")
    def web(path: str):
        if path.startswith("api/"):
            raise GrantError("ENDPOINT_NOT_FOUND", 404)
        root = settings.web_root.resolve()
        target = (root / path).resolve()
        if target.is_relative_to(root) and target.is_file():
            return FileResponse(target)
        if (root / "index.html").is_file():
            return FileResponse(root / "index.html")
        return JSONResponse({"error": {"code": "FRONTEND_NOT_BUILT"}}, status_code=503)

    return app
