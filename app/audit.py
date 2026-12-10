"""Off-path rule auditing: prober reports always, Qwen test proposals optionally.

Nothing here runs inside an HTTP request. New translations are appended to a
JSONL file; when OLLAMA_BASE_URL is set, a single background worker asks a
local Qwen model for candidate test cases (bounded queue, one job at a time).
Qwen's expectations are only candidates for human review, never authority.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import urllib.request

log = logging.getLogger("nightwatch.audit")


def rule_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class Auditor:
    def __init__(self, directory: str | None = None, ollama_url: str | None = None,
                 model: str | None = None, queue_size: int = 32):
        self.dir = directory or os.environ.get("AUDIT_DIR", "audit")
        self.ollama = (ollama_url or os.environ.get("OLLAMA_BASE_URL") or "").rstrip("/")
        self.model = model or os.environ.get("QWEN_MODEL", "qwen3:0.6b")
        self.queue: asyncio.Queue | None = None
        self.queue_size = queue_size
        self.seen: set[str] = set()
        self.worker: asyncio.Task | None = None

    def _write(self, name: str, record: dict) -> None:
        try:
            os.makedirs(self.dir, exist_ok=True)
            with open(os.path.join(self.dir, name), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            log.exception("audit write failed")

    def on_compiled(self, text: str, compiled: dict, report: dict) -> None:
        h = rule_hash(text)
        self._write("translations.jsonl", {"hash": h, "ts": time.time(), "text": text,
                                           "compiled": compiled, "probe": report})
        if not self.ollama or h in self.seen:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self.queue is None:
            self.queue = asyncio.Queue(self.queue_size)
            self.worker = loop.create_task(self._run())
        if self.worker is None or self.worker.done():
            self.worker = loop.create_task(self._run())
        try:
            self.queue.put_nowait((h, text, compiled))
            self.seen.add(h)
        except asyncio.QueueFull:
            self._write("qwen.jsonl", {"hash": h, "status": "deferred", "text": text})

    async def _run(self) -> None:
        assert self.queue is not None
        while True:
            h, text, compiled = await self.queue.get()
            try:
                cases = None
                for attempt in range(4):  # the model may still be downloading at startup
                    try:
                        cases = await asyncio.to_thread(self._ask_qwen, text)
                        break
                    except Exception:
                        if attempt == 3:
                            raise
                        await asyncio.sleep(30)
                self._write("qwen.jsonl", {"hash": h, "status": "pending_review", "text": text,
                                           "compiled": compiled, "candidates": cases})
            except Exception as exc:
                self._write("qwen.jsonl", {"hash": h, "status": "error", "error": repr(exc)[:300]})

    def _ask_qwen(self, text: str) -> list:
        prompt = ("Propose 3 test cases for this bank fraud rule. For each give the fact values "
                  "to use, whether the rule should match, and the exact phrase of the rule that "
                  "decides it. Test exact thresholds and values just either side. "
                  'Reply as JSON {"cases": [{"facts": {...}, "match": true, "quote": "..."}]}.\n'
                  f"Rule: {text}")
        body = {"model": self.model, "prompt": prompt, "stream": False, "format": "json",
                "options": {"temperature": 0}}
        req = urllib.request.Request(f"{self.ollama}/api/generate", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            out = json.loads(resp.read())
        return json.loads(out.get("response") or "{}").get("cases", [])
