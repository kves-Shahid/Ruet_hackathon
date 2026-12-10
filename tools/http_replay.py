"""Replay a bundled night against a running service over real HTTP(S).

Usage:
  python tools/http_replay.py https://your-domain.example        # grader order
  python tools/http_replay.py http://localhost:8000 --order reversed --session-suffix -x1

Each run uses a fresh session id (suffix) so it never collides with a live night.
Checks status and body (except explanation) per delivery, health, and latency.
Exit code 0 when every check passes.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import copy
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.replay import ORDERS, load_fixture, waves_for  # noqa: E402


def call(url: str, payload: dict | None) -> tuple[int, object, float]:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="GET" if payload is None else "POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "nw-replay"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    dt = time.perf_counter() - t0
    try:
        return status, json.loads(raw), dt
    except ValueError:
        return status, raw.decode(errors="replace"), dt


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base_url")
    ap.add_argument("--fixture", default="night0")
    ap.add_argument("--order", default="grader", choices=ORDERS)
    ap.add_argument("--session-suffix", default=f"-replay-{int(time.time())}")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    status, body, dt = call(base + "/health", None)
    print(f"GET /health -> {status} {body} ({dt * 1000:.0f} ms)")
    ok = status == 200 and body == {"status": "ok"}

    night = load_fixture(args.fixture)
    by_seq = {}
    for d in night["deliveries"]:
        d = copy.deepcopy(d)
        d["event"]["session_id"] += args.session_suffix
        by_seq[d["event"]["seq"]] = d
    worst = 0.0
    with cf.ThreadPoolExecutor(max_workers=32) as pool:
        for wave in waves_for(night, args.order):
            futs = [(s, pool.submit(call, base + "/decide", by_seq[s]["event"])) for s in wave]
            for s, fut in futs:
                st, b, dt = fut.result()
                worst = max(worst, dt)
                exp = by_seq[s]
                strip = (lambda x: {k: v for k, v in x.items() if k != "explanation"}
                         if isinstance(x, dict) else x)
                good = st == exp["status"] and strip(b) == strip(exp["body"])
                ok &= good
                print(f"seq {s}: {st} {b.get('decision') if isinstance(b, dict) else b} "
                      f"{'OK' if good else 'MISMATCH'} ({dt * 1000:.0f} ms)")
                if not good:
                    print("   expected:", json.dumps(strip(exp["body"])))
                    print("   got:     ", json.dumps(strip(b)))
    print(f"worst latency {worst * 1000:.0f} ms (limit 8000) -> {'PASS' if ok and worst < 8 else 'FAIL'}")
    return 0 if ok and worst < 8 else 1


if __name__ == "__main__":
    sys.exit(main())
