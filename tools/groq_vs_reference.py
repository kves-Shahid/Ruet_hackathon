"""Score Groq alone (no deterministic fallback) on every rule text of a suite.

Compiles each distinct rule text with the production LLM path (two parallel
translations, prober checks, one re-ask) and compares with the reference
translation from app/fallback.py. Paced to stay under the tokens-per-minute limit.

Usage: python tools/groq_vs_reference.py fixtures/edge_suite_1000.json [--concurrency 4]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.compiler import GroqCompiler, normalize  # noqa: E402
from app.fallback import translate  # noqa: E402
from tools.groq_eval import same  # noqa: E402


def texts_of(suite: dict) -> list[str]:
    out = set()
    for c in suite["cases"]:
        for d in c["deliveries"]:
            e = d.get("event") or {}
            rs = e.get("rules") or (e.get("config") or {}).get("rules") if isinstance(e, dict) else None
            if rs:
                out |= {r["text"] for r in rs["rules"] if r.get("enabled")}
    return sorted(out)


async def main_async(path: str, concurrency: int, model: str) -> int:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    with open(path, encoding="utf-8") as fh:
        texts = texts_of(json.load(fh))
    comp = GroqCompiler(key if model == "groq" else "")
    if model == "groq":
        if not key:
            print("GROQ_API_KEY not set; skipping")
            return 0
        comp.qwen_translate = False
    else:
        if not comp.ollama:
            print("OLLAMA_BASE_URL not set; skipping")
            return 0
        comp.qwen_translate, comp.parallel = True, 0   # Qwen only
    gate = asyncio.Semaphore(concurrency)
    rows = []

    async def one(t):
        async with gate:
            t0 = time.monotonic()
            try:
                best = await comp._compile_llm(t, time.monotonic() + 6.0)
            except Exception as exc:
                best = None
                err = repr(exc)[:120]
            else:
                err = None
            dt = time.monotonic() - t0
            ref = normalize(translate(t))
            ok = best is not None and same(best[0], ref)
            rows.append({"text": t, "ok": ok, "verified": bool(best and best[1].ok), "s": round(dt, 2),
                         "err": err, "got": best[0] if best and not ok else None})

    t0 = time.monotonic()
    await asyncio.gather(*(one(t) for t in texts))
    ok = sum(r["ok"] for r in rows)
    lat = sorted(r["s"] for r in rows)
    print(f"{model.upper()} ALONE vs reference: {ok}/{len(rows)} rule texts correct "
          f"({sum(r['verified'] for r in rows)} passed every check); latency p50 {lat[len(lat) // 2]}s, "
          f"max {lat[-1]}s (budget 6s); {time.monotonic() - t0:.0f}s total")
    for r in rows:
        if not r["ok"]:
            print("  WRONG:", r["text"][:110], "|", r["err"] or json.dumps(r["got"])[:240])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("suite")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--model", choices=["groq", "qwen"], default="groq")
    ap.add_argument("--budget", type=float, default=6.0)
    a = ap.parse_args()
    return asyncio.run(main_async(a.suite, a.concurrency, a.model))


if __name__ == "__main__":
    sys.exit(main())
