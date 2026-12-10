"""Run the 1000-case edge suite (night_watch_edge_suite_v1) against Night Watch.

Modes
  in-process (default): a fresh app per run; white-box final-state checks too.
      --compiler reference   TEST-ONLY reference translations, no model: checks the engine,
                             ledger and ordering in isolation (never used by the service)
      --compiler nokey       the production compiler without a Groq key (local Qwen only)
      --compiler groq        live Groq (GROQ_API_KEY)
  --url BASE: over real HTTP against a running service (e.g. local Docker or the VPS);
      session ids get a unique suffix so reruns never collide.

Follows the suite's runner_instructions: sequential / concurrent (stagger_ms) / sleep
steps, raw_body sent verbatim, duplicates must repeat the first response exactly,
explanation only needs to be a non-empty string.

Usage:
  python tools/edge_runner.py SUITE.json [--compiler reference|groq] [--url URL]
         [--only CATEGORY] [--parallel 40] [--report out.json]
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import concurrent.futures as cf
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def canonical(ev) -> str:
    return json.dumps(ev, sort_keys=True)


def compare(expected_status: int, expected: dict, status: int, body) -> list[str]:
    errs = []
    if status != expected_status:
        errs.append(f"status {status} != {expected_status}")
    if not isinstance(body, dict):
        return errs + [f"body not JSON object: {str(body)[:120]}"]
    for k, want in expected.items():
        got = body.get(k)
        if k == "explanation":
            if not isinstance(got, str) or not got:
                errs.append("explanation empty")
            continue
        if k == "balance_after" and want is None and got is None:
            continue
        if k == "facts" and not want and not got:
            continue
        if got != want:
            errs.append(f"{k}: got {json.dumps(got, ensure_ascii=False)[:200]} "
                        f"want {json.dumps(want, ensure_ascii=False)[:200]}")
    return errs


class Transport:
    async def send(self, delivery: dict) -> tuple[int, object]:
        raise NotImplementedError


class InProcess(Transport):
    def __init__(self, compiler_kind: str):
        from app.api import create_app
        from app.compiler import Compiler, GroqCompiler

        if compiler_kind == "reference":
            from tools.edge_reference import translate

            class Reference(Compiler):
                verify = False

                async def compile_rule_raw(self, text, deadline, feedback=None):
                    return translate(text)
            compiler = Reference()
        elif compiler_kind == "nokey":
            compiler = GroqCompiler("")      # no Groq key: local Qwen only (if OLLAMA_BASE_URL)
        else:
            compiler = GroqCompiler(os.environ["GROQ_API_KEY"])
        self.app = create_app(compiler)

    async def send(self, delivery):
        from app.asgi_client import post
        if "raw_body" in delivery:
            return await post(self.app, delivery["raw_body"].encode())
        return await post(self.app, delivery["event"])

    def final_state(self, sid: str) -> dict | None:
        sess = self.app.state.manager.sessions.get(sid)
        if sess is None:
            return None
        return {"available_balances": dict(sess.balances),
                "frozen_accounts": sorted(sess.frozen),
                "open_hold_sequences": sorted(s for s, h in sess.holds.items() if h["open"]),
                "confirmed_fraud_payees": sorted(sess.fraud_payees),
                "holds_used_by_hour": {k: v for k, v in sess.hold_used.items() if v},
                "skipped_sequences": sorted(sess.skipped)}


class Http(Transport):
    def __init__(self, base: str, suffix: str):
        self.base, self.suffix = base.rstrip("/"), suffix
        self.pool = cf.ThreadPoolExecutor(max_workers=128)

    def _rename(self, delivery: dict, case_sid: str):
        if "raw_body" in delivery:
            return delivery["raw_body"].replace(case_sid, case_sid + self.suffix).encode()
        ev = json.loads(json.dumps(delivery["event"]))
        if isinstance(ev, dict) and isinstance(ev.get("session_id"), str):
            ev["session_id"] = ev["session_id"].replace(case_sid, case_sid + self.suffix)
        return json.dumps(ev).encode()

    def _post(self, body: bytes):
        req = urllib.request.Request(self.base + "/decide", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except Exception as e:  # timeout etc.
            return 0, f"transport error: {e!r}"
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw.decode(errors="replace")

    async def send(self, delivery):
        body = self._rename(delivery, delivery["_case_sid"])
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._post, body)

    def final_state(self, sid):
        return None


async def run_case(case: dict, tr: Transport) -> dict:
    by_id = {d["delivery_id"]: d for d in case["deliveries"]}
    sid = case["night"]
    for d in case["deliveries"]:
        d["_case_sid"] = sid
    results: list[tuple[dict, int, object, float]] = []
    t_case = time.monotonic()

    async def one(d):
        t0 = time.monotonic()
        st, body = await tr.send(d)
        results.append((d, st, body, time.monotonic() - t0))

    for step in case["execution"]:
        mode = step["mode"]
        if mode == "sleep":
            await asyncio.sleep(step.get("delay_ms", 0) / 1000)
        elif mode == "sequential":
            for did in step["delivery_ids"]:
                await one(by_id[did])
        elif mode == "concurrent":
            stagger = step.get("stagger_ms", 0) / 1000
            tasks = []
            for did in step["delivery_ids"]:
                tasks.append(asyncio.create_task(one(by_id[did])))
                if stagger:
                    await asyncio.sleep(stagger)
            await asyncio.gather(*tasks)
    errors: list[str] = []
    first_by_event: dict[str, object] = {}
    for d, st, body, dt in results:
        tag = f"{d['delivery_id']}"
        if "event" in d and isinstance(d["event"], dict) and "seq" in d["event"]:
            tag += f"/seq{d['event']['seq']}"
        for e in compare(d["status"], d.get("body", {}), st, body):
            errors.append(f"{tag}: {e}")
        if dt > 8:
            errors.append(f"{tag}: took {dt:.1f}s")
        key = canonical(d.get("event", d.get("raw_body")))
        if st == 200:
            if key in first_by_event and first_by_event[key] != body:
                errors.append(f"{tag}: duplicate answer differs from the first")
            first_by_event.setdefault(key, body)
    want_state = case.get("expected_final_state")
    got_state = tr.final_state(sid)
    if want_state and got_state is not None:
        for k, v in want_state.items():
            g = got_state.get(k)
            if k == "available_balances":
                g = {a: b for a, b in g.items() if a in v}
            if g != v:
                errors.append(f"final_state {k}: got {g} want {v}")
    return {"case_id": case["case_id"], "category": case["category"], "ok": not errors,
            "errors": errors, "seconds": round(time.monotonic() - t_case, 2)}


async def run_all(cases, tr, parallel: int):
    gate = asyncio.Semaphore(parallel)

    async def gated(c):
        async with gate:
            return await run_case(c, tr)
    return await asyncio.gather(*(gated(c) for c in cases))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("suite")
    ap.add_argument("--compiler", default="reference", choices=["reference", "nokey", "groq"])
    ap.add_argument("--url")
    ap.add_argument("--only")
    ap.add_argument("--parallel", type=int, default=40)
    ap.add_argument("--report")
    ap.add_argument("--show", type=int, default=25)
    args = ap.parse_args()
    with open(args.suite, encoding="utf-8") as fh:
        suite = json.load(fh)
    cases = [c for c in suite["cases"] if not args.only or c["category"] == args.only]
    tr = Http(args.url, f"-{int(time.time())}") if args.url else InProcess(args.compiler)
    t0 = time.monotonic()
    res = asyncio.run(run_all(cases, tr, args.parallel))
    by_cat = collections.defaultdict(lambda: [0, 0])
    for r in res:
        by_cat[r["category"]][0] += r["ok"]
        by_cat[r["category"]][1] += 1
    passed = sum(r["ok"] for r in res)
    where = args.url or f"in-process, compiler={args.compiler}"
    print(f"EDGE SUITE ({where}): {passed}/{len(res)} cases passed in {time.monotonic() - t0:.0f}s")
    for cat, (ok, n) in sorted(by_cat.items(), key=lambda kv: kv[1][0] / kv[1][1]):
        print(f"  {cat:<36} {ok:>3}/{n}")
    shown = 0
    for r in res:
        if not r["ok"] and shown < args.show:
            shown += 1
            print(f"FAIL {r['case_id']} [{r['category']}]: " + " | ".join(r["errors"][:3]))
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=1, ensure_ascii=False)
    return 0 if passed == len(res) else 1


if __name__ == "__main__":
    sys.exit(main())
