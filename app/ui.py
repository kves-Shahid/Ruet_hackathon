"""Read-only dashboard API and the React page (for judges and demos).

The grader only calls /health and /decide; these routes never change state. The
live translator calls the LLMs, so it is rate-limited globally and can be switched
off with NW_UI_TRANSLATE=0 to keep the Groq quota for the grader.
"""
from __future__ import annotations

import collections
import json
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from . import prober
from .compiler import COMPILER_VERSION, Compiler
from .keywords import OUT_TYPES, IN_TYPES
from .sessions import Manager

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
RESULTS = os.path.join(STATIC, "results.json")
STARTED = time.time()


def _event_row(seq: int, event: dict | None, result: tuple[int, dict] | None) -> dict:
    status, body = result if result else (None, {})
    ev = event or {}
    return {"seq": seq, "type": ev.get("type"), "ts": ev.get("ts"), "amount": ev.get("amount"),
            "account": ev.get("account_id"), "status": status,
            "decision": body.get("decision") or body.get("error"),
            "reason_codes": body.get("reason_codes"), "matched_rules": body.get("matched_rules"),
            "actions": body.get("actions"), "balance_after": body.get("balance_after"),
            "facts": body.get("facts"), "explanation": body.get("explanation")}


def register(app: FastAPI, manager: Manager, compiler: Compiler) -> None:
    budget = {"window": 0.0, "used": 0}
    per_minute = int(os.environ.get("NW_UI_TRANSLATE_PER_MIN", "6"))

    @app.get("/", include_in_schema=False)
    @app.get("/ui", include_in_schema=False)
    async def page():
        return FileResponse(os.path.join(STATIC, "index.html"))

    @app.get("/api/overview")
    async def overview():
        decisions = collections.Counter()
        events = 0
        for sess in manager.sessions.values():
            for status, body in sess.results.values():
                events += 1
                decisions[body.get("decision") or body.get("error") or str(status)] += 1
        return {"status": "ok", "uptime_s": int(time.time() - STARTED),
                "compiler": COMPILER_VERSION, "model": os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b"),
                "local_model": os.environ.get("QWEN_MODEL", "qwen3:0.6b") if os.environ.get("OLLAMA_BASE_URL") else None,
                "nights": len(manager.sessions), "events": events, "decisions": decisions,
                "translations_by_model": compiler.sources, "cached_translations": len(compiler.cache),
                "translator_enabled": os.environ.get("NW_UI_TRANSLATE", "1") == "1"}

    @app.get("/api/sessions")
    async def sessions():
        out = []
        for sid, s in list(manager.sessions.items())[-200:]:
            out.append({"session_id": sid, "events": len(s.results), "next_seq": s.next_seq,
                        "ended": s.ended_at is not None, "balances": s.balances,
                        "frozen": sorted(s.frozen), "rules": len(s.rules or []),
                        "skipped": sorted(s.skipped)})
        return list(reversed(out))

    @app.get("/api/sessions/{sid}")
    async def session(sid: str):
        s = manager.sessions.get(sid)
        if s is None:
            return JSONResponse({"error": "NOT_FOUND"}, status_code=404)
        seqs = sorted(set(s.results) | set(s.processed))
        return {"session_id": sid, "balances": s.balances, "frozen": sorted(s.frozen),
                "open_holds": sorted(q for q, h in s.holds.items() if h["open"]),
                "holds_used_by_hour": s.hold_used, "skipped": sorted(s.skipped),
                "confirmed_fraud_payees": sorted(s.fraud_payees), "default": s.default,
                "rules": [{k: r.get(k) for k in ("id", "priority", "text", "source", "when", "then", "stop")}
                          for r in (s.rules or [])],
                "events": [_event_row(q, s.processed.get(q), s.results.get(q)) for q in seqs],
                "money_types": list(OUT_TYPES + IN_TYPES)}

    @app.post("/api/translate")
    async def translate(request: Request):
        if os.environ.get("NW_UI_TRANSLATE", "1") != "1":
            return JSONResponse({"error": "TRANSLATOR_DISABLED"}, status_code=403)
        try:
            body = json.loads(await request.body())
            text = str(body.get("text", ""))[:2000].strip()
        except Exception:
            return JSONResponse({"error": "BAD_REQUEST"}, status_code=400)
        if not text:
            return JSONResponse({"error": "EMPTY_TEXT"}, status_code=400)
        now = time.monotonic()
        if now - budget["window"] > 60:
            budget["window"], budget["used"] = now, 0
        if budget["used"] >= per_minute and text not in compiler.cache:
            return JSONResponse({"error": "RATE_LIMITED", "retry_in_s": int(60 - (now - budget["window"]))},
                                status_code=429)
        budget["used"] += text not in compiler.cache
        t0 = time.monotonic()
        try:
            rule = await compiler.compile_text(text, time.monotonic() + 8)
        except Exception as exc:
            return JSONResponse({"error": "COMPILATION_FAILED", "detail": repr(exc)[:200]}, status_code=422)
        return {"compiled": rule, "source": compiler.source_of.get(text, "cached"),
                "checks": compiler.report_of.get(text) or prober.probe(text, rule).as_dict(),
                "boundaries": prober.boundaries(text), "outcome_words": prober.parse_outcome(text),
                "seconds": round(time.monotonic() - t0, 2)}

    @app.get("/api/results")
    async def results():
        try:
            with open(RESULTS, encoding="utf-8") as fh:
                return json.load(fh)
        except OSError:
            return {"runs": []}
