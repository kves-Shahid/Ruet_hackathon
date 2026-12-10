"""Live evaluation of the Groq compiler (needs GROQ_API_KEY; runs in GitHub Actions).

For each rule of fixtures/eval_rules.json (desk-style English + expected translation):
* raw   — the model's first answer, normalised, compared with the expected rule;
* final — the production path (model + prober repair + one re-ask) under the same
          6-second budget the service uses.
Then Night 0 is replayed end to end with live compilation (no recorded rules).

Exit code 0 when every final translation is correct, every compile finishes inside
the budget, and Night 0 passes.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.compiler import COMPILER_VERSION, GroqCompiler, normalize  # noqa: E402
from app.sessions import COMPILE_BUDGET_S  # noqa: E402


def canon(c):
    if isinstance(c, dict):
        if "all" in c or "any" in c:
            k = "all" if "all" in c else "any"
            return {k: sorted((canon(x) for x in c[k]), key=lambda x: json.dumps(x, sort_keys=True))}
        if "not" in c:
            return {"not": canon(c["not"])}
        return {"fact": c["fact"], "op": c["op"], "value": None if c["op"] == "is_missing" else c.get("value")}
    return c


def same(a: dict, b: dict) -> bool:
    return canon(a["when"]) == canon(b["when"]) and a["then"] == b["then"] and a["stop"] == b["stop"]


async def evaluate(key: str) -> tuple[bool, list[dict]]:
    with open("fixtures/eval_rules.json", encoding="utf-8") as fh:
        cases = json.load(fh)
    raw_comp, final_comp = GroqCompiler(key), GroqCompiler(key)

    async def one(case):
        expected = normalize(case["expected"])
        t0 = time.monotonic()
        try:
            raw = normalize(await raw_comp.compile_rule_raw(case["text"], time.monotonic() + 20))
            raw_ok, raw_err = same(raw, expected), None
        except Exception as exc:
            raw, raw_ok, raw_err = None, False, repr(exc)[:200]
        t1 = time.monotonic()
        try:
            final = await final_comp.compile_text(case["text"], t1 + COMPILE_BUDGET_S)
            final_ok, final_err = same(final, expected), None
        except Exception as exc:
            final, final_ok, final_err = None, False, repr(exc)[:200]
        return {"id": case["id"], "raw_ok": raw_ok, "final_ok": final_ok,
                "raw_s": round(t1 - t0, 2), "final_s": round(time.monotonic() - t1, 2),
                "raw_err": raw_err, "final_err": final_err,
                "got": final if not final_ok else None, "expected": expected if not final_ok else None,
                "raw_got": raw if not raw_ok else None}

    gate = asyncio.Semaphore(int(os.environ.get("EVAL_CONCURRENCY", "3")))

    async def gated(case):
        async with gate:  # stay well under the tokens-per-minute limit
            return await one(case)
    rows = await asyncio.gather(*(gated(c) for c in cases))
    return all(r["final_ok"] and r["final_s"] <= COMPILE_BUDGET_S for r in rows), rows


async def night0_live(key: str) -> bool:
    from app.api import create_app
    from app.asgi_client import post
    from app.replay import load_fixture, waves_for

    night = load_fixture("night0")
    app = create_app(GroqCompiler(key))
    by_seq = {d["event"]["seq"]: d for d in night["deliveries"]}
    ok = True
    for wave in waves_for(night, "grader"):
        t0 = time.monotonic()
        outs = await asyncio.gather(*(post(app, by_seq[s]["event"]) for s in wave))
        dt = time.monotonic() - t0
        for s, (st, body) in zip(wave, outs):
            exp = by_seq[s]
            strip = (lambda x: {k: v for k, v in x.items() if k != "explanation"}
                     if isinstance(x, dict) else x)
            good = st == exp["status"] and strip(body) == strip(exp["body"]) and dt < 8
            ok &= good
            print(f"  night0 seq {s}: {st} {body.get('decision') if isinstance(body, dict) else body}"
                  f" {'OK' if good else 'MISMATCH'} ({dt:.2f}s)")
    return ok


def main() -> int:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        print("GROQ_API_KEY not set; skipping live evaluation")
        return 0
    print(f"compiler {COMPILER_VERSION}, model {os.environ.get('GROQ_MODEL', 'openai/gpt-oss-20b')}, "
          f"reasoning {os.environ.get('GROQ_REASONING_EFFORT', 'medium')}")
    n0 = asyncio.run(night0_live(key))           # first, like a real night, with a fresh quota
    print("night0 live:", "PASS" if n0 else "FAIL")
    passed, rows = asyncio.run(evaluate(key))
    raw_n = sum(r["raw_ok"] for r in rows)
    fin_n = sum(r["final_ok"] for r in rows)
    for r in rows:
        print(f"{r['id']:<28} raw {'OK ' if r['raw_ok'] else 'BAD'} {r['raw_s']:>5}s | "
              f"final {'OK ' if r['final_ok'] else 'BAD'} {r['final_s']:>5}s"
              + (f" | raw_err {r['raw_err']}" if r["raw_err"] else "")
              + (f" | final_err {r['final_err']}" if r["final_err"] else ""))
        if r["raw_got"] and not r["raw_ok"]:
            print("    raw got:  ", json.dumps(r["raw_got"], ensure_ascii=False))
        if not r["final_ok"]:
            print("    final got:", json.dumps(r["got"], ensure_ascii=False))
            print("    expected: ", json.dumps(r["expected"], ensure_ascii=False))
    print(f"raw accuracy {raw_n}/{len(rows)}, final accuracy (with prober) {fin_n}/{len(rows)}, "
          f"worst final latency {max(r['final_s'] for r in rows)}s (budget {COMPILE_BUDGET_S}s)")
    return 0 if passed and n0 else 1


if __name__ == "__main__":
    sys.exit(main())
