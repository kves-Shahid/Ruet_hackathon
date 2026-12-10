"""Replay a bundled night against a fresh in-process app instance.

Shared by the tests, the MCP server and CI, so a result shown in the demo can be
reproduced from the repository. Live sessions are never touched.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import time

FIXTURES = {"night0": "fixtures/night0.json"}
ORDERS = ("grader", "in_order", "reversed", "duplicates")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _path(rel: str) -> str:
    return os.path.join(ROOT, rel)


def load_fixture(fixture_id: str) -> dict:
    if fixture_id not in FIXTURES:
        raise ValueError(f"unknown fixture {fixture_id!r}; bundled: {sorted(FIXTURES)}")
    with open(_path(FIXTURES[fixture_id]), encoding="utf-8") as fh:
        return json.load(fh)


def load_recorded() -> dict:
    with open(_path("fixtures/recorded_rules.json"), encoding="utf-8") as fh:
        return json.load(fh)


def waves_for(night: dict, order: str) -> list[list[int]]:
    seqs = [d["event"]["seq"] for d in night["deliveries"]]
    if order == "in_order":
        return [[s] for s in sorted(seqs)]
    if order == "reversed":
        first, rest = min(seqs), sorted(seqs)[1:]
        return [[first], list(reversed(rest))]
    waves: list[list[int]] = []
    current_block = None
    for d in night["deliveries"]:
        s = d["event"]["seq"]
        if d.get("wave") == "ooo":
            key = ("ooo", d.get("block"))
            if current_block == key:
                waves[-1].append(s)
            else:
                waves.append([s])
            current_block = key
        else:
            waves.append([s])
            current_block = None
    # Out-of-order waves are sent in the order the fixture's "waves" field gives.
    ooo_orders = [w["order"] for w in night.get("waves", []) if w.get("kind") == "ooo" and "order" in w]
    i = 0
    for w in waves:
        if len(w) > 1 and i < len(ooo_orders) and sorted(w) == sorted(ooo_orders[i]):
            w[:] = ooo_orders[i]
            i += 1
    if order == "duplicates":
        waves = [w + w for w in waves]
    return waves


def inject_bug(recorded: dict, kind: str) -> dict:
    """Deliberate translation bugs for demos: gte_to_gt, lte_to_lt, drop_stop."""
    bad = copy.deepcopy(recorded)

    def walk(c):
        if isinstance(c, dict):
            if kind == "gte_to_gt" and c.get("op") == "gte":
                c["op"] = "gt"
            if kind == "lte_to_lt" and c.get("op") == "lte":
                c["op"] = "lt"
            for k in ("all", "any"):
                for x in c.get(k, []) if isinstance(c.get(k), list) else []:
                    walk(x)
            if "not" in c:
                walk(c["not"])
    for rule in bad.values():
        walk(rule["when"])
        if kind == "drop_stop":
            rule["stop"] = False
    return bad


async def _run(night: dict, waves: list[list[int]], translations: dict, verify: bool) -> dict:
    from .api import create_app
    from .compiler import StaticCompiler

    compiler = StaticCompiler(translations)
    compiler.verify = verify
    app = create_app(compiler)
    from .asgi_client import post

    by_seq = {d["event"]["seq"]: d for d in night["deliveries"]}
    got: dict[int, list] = {}
    t0 = time.perf_counter()
    for wave in waves:
        outs = await asyncio.gather(*(post(app, by_seq[s]["event"]) for s in wave))
        for s, o in zip(wave, outs):
            got.setdefault(s, []).append(o)
    elapsed = (time.perf_counter() - t0) * 1000
    manager = app.state.manager
    balances = {sid: dict(sess.balances) for sid, sess in manager.sessions.items()}
    return {"got": got, "elapsed_ms": round(elapsed, 1), "balances": balances}


def _strip(body):
    return {k: v for k, v in body.items() if k != "explanation"} if isinstance(body, dict) else body


def replay_night(fixture_id: str = "night0", order: str = "grader", inject: str | None = None,
                 verify: bool = False, translations: dict | None = None) -> dict:
    if order not in ORDERS:
        raise ValueError(f"order must be one of {ORDERS}")
    night = load_fixture(fixture_id)
    recorded = translations if translations is not None else load_recorded()
    if inject:
        recorded = inject_bug(recorded, inject)
    waves = waves_for(night, order)
    res = asyncio.run(_run(night, waves, recorded, verify))
    per_seq, diffs = [], []
    for d in night["deliveries"]:
        s = d["event"]["seq"]
        for status, body in res["got"][s]:
            ok = status == d["status"] and _strip(body) == _strip(d["body"])
            per_seq.append({"seq": s, "status": status, "decision": body.get("decision")
                            if isinstance(body, dict) else None,
                            "expected_decision": d["body"].get("decision"), "ok": ok})
            if not ok:
                diffs.append({"seq": s, "expected": {"status": d["status"], "body": _strip(d["body"])},
                              "got": {"status": status, "body": _strip(body)}})
    return {"fixture": fixture_id, "order": order, "waves": waves, "inject": inject, "verify": verify,
            "pass": not diffs, "diffs": diffs, "per_seq": per_seq,
            "final_balances": res["balances"], "elapsed_ms": res["elapsed_ms"]}
