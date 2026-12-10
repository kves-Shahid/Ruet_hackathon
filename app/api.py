"""HTTP surface: GET /health and POST /decide (Problem Statement §5).

The body is read raw and parsed by hand so every failure maps to the contest's
exact status and error code; FastAPI's own request validation is never used,
and every error the framework itself would produce is rewritten as JSON.
"""
from __future__ import annotations

import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .audit import Auditor
from .compiler import Compiler, from_env
from .sessions import Manager
from . import ui

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("nightwatch.api")

MAX_BODY_BYTES = 1_000_000  # a real event is a few KB; anything larger is not a valid event


def _malformed() -> JSONResponse:
    return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)


def create_app(compiler: Compiler | None = None) -> FastAPI:
    auditor = Auditor()
    if compiler is None:
        compiler = from_env(on_compiled=auditor.on_compiled)
    manager = Manager(compiler)
    app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False)
    app.state.manager = manager

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse({"error": code}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        log.exception("unhandled error")
        return JSONResponse({"error": "INTERNAL"}, status_code=500)

    ui.register(app, manager, compiler)

    @app.api_route("/health", methods=["GET", "HEAD"])
    async def health():
        return {"status": "ok"}

    @app.post("/decide")
    @app.post("/decide/", include_in_schema=False)
    async def decide(request: Request):
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return _malformed()
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY_BYTES:
                return _malformed()
        try:
            event = json.loads(bytes(raw))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return _malformed()
        if not isinstance(event, dict):
            return _malformed()
        status, body = await manager.handle(event)
        return JSONResponse(body, status_code=status)

    return app


app = create_app()
