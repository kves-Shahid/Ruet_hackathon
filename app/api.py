"""HTTP surface: GET /health and POST /decide (Problem Statement §5).

The body is read raw and parsed by hand so every failure maps to the contest's
exact status and error code; FastAPI's own request validation is never used.
"""
from __future__ import annotations

import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .audit import Auditor
from .compiler import Compiler, from_env
from .sessions import Manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def create_app(compiler: Compiler | None = None) -> FastAPI:
    auditor = Auditor()
    if compiler is None:
        compiler = from_env(on_compiled=auditor.on_compiled)
    manager = Manager(compiler)
    app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.manager = manager

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/decide")
    async def decide(request: Request):
        raw = await request.body()
        try:
            event = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
        if not isinstance(event, dict):
            return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
        status, body = await manager.handle(event)
        return JSONResponse(body, status_code=status)

    return app


app = create_app()
