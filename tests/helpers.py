"""Test helpers that drive the real ASGI app in-process (no HTTP client library).

Requests are dispatched as concurrent asyncio tasks on one event loop, which is
how Uvicorn runs the service, so ordering, gap timers and races are exercised
for real.
"""
from __future__ import annotations

import asyncio
import json

from app.api import create_app
from app.compiler import StaticCompiler


async def asgi_call(app, method: str, path: str, body: bytes = b"") -> tuple[int, object]:
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
             "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
             "root_path": "", "headers": [(b"content-type", b"application/json"),
                                          (b"content-length", str(len(body)).encode())],
             "client": ("test", 1), "server": ("test", 80)}
    sent = False
    status, chunks = 0, []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app(scope, receive, send)
    raw = b"".join(chunks)
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw.decode(errors="replace")


def make_app(compiled: dict[str, dict] | None = None, compiler=None):
    return create_app(compiler or StaticCompiler(compiled or {}))


async def post(app, event) -> tuple[int, object]:
    body = event if isinstance(event, (bytes, bytearray)) else json.dumps(event).encode()
    return await asgi_call(app, "POST", "/decide", bytes(body))


def run_night(deliveries: list[dict], compiled: dict[str, dict]) -> list[tuple[int, dict]]:
    async def go():
        app = make_app(compiled)
        return [await post(app, d) for d in deliveries]
    return asyncio.run(go())


def run_waves(waves: list[list[dict]], compiled: dict[str, dict], pause_s: float = 0.0):
    """Each wave is sent concurrently; waves are sequential. Keyed by (session_id, seq)."""
    async def go():
        app = make_app(compiled)
        out: dict[tuple[str, int], list] = {}
        for i, wave in enumerate(waves):
            res = await asyncio.gather(*(post(app, d) for d in wave))
            for d, r in zip(wave, res):
                out.setdefault((d.get("session_id"), d.get("seq")), []).append(r)
            if pause_s and i < len(waves) - 1:
                await asyncio.sleep(pause_s)
        return out
    return asyncio.run(go())


def load_recorded() -> dict[str, dict]:
    with open("fixtures/recorded_rules.json", encoding="utf-8") as fh:
        return json.load(fh)
