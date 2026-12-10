"""Minimal in-process ASGI client (no HTTP library): drives the real app on one loop."""
from __future__ import annotations

import asyncio
import json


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


async def post(app, event) -> tuple[int, object]:
    body = event if isinstance(event, (bytes, bytearray)) else json.dumps(event).encode()
    return await asgi_call(app, "POST", "/decide", bytes(body))
