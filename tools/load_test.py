"""Load test over real HTTP: many nights at once, bursts, duplicates, a dropped event.

Usage: python tools/load_test.py http://127.0.0.1:8000 [--nights 10] [--burst 30]

Every night (all running concurrently):
  1. SESSION_START (balance 100000, rules from the recorded Night 0 texts, so no model call)
  2. a burst of BURST transfers of 5000 Taka sent at once, in shuffled order, plus duplicates
  3. seq BURST+3 sent while BURST+2 is missing -> processed after the gap timeout;
     then the late BURST+2 -> 409 STALE_SEQ
  4. SESSION_END
Checks: statuses, duplicates identical, exactly 20 approvals (100000 / 5000), balances step
down by 5000 in seq order and never go negative, nights isolated, every request < 8 s.
Exit code 0 when all checks pass.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.replay import load_fixture  # noqa: E402

AMOUNT, BALANCE = 5000, 100000
CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Rajshahi", "account_age_days": 1460, "last_active_days": 1}


def post(base: str, event: dict) -> tuple[int, object, float]:
    req = urllib.request.Request(base + "/decide", data=json.dumps(event).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    dt = time.perf_counter() - t0
    try:
        return status, json.loads(raw), dt
    except ValueError:
        return status, raw.decode(errors="replace"), dt


def ts(minute: int, second: int = 0) -> str:
    return f"2026-12-10T{22 + minute // 60:02d}:{minute % 60:02d}:{second:02d}+06:00"


def night(base: str, sid: str, burst: int, pool: cf.ThreadPoolExecutor) -> tuple[list[str], list[float]]:
    errors, lat = [], []
    rules = load_fixture("night0")["deliveries"][4]["event"]["rules"]
    start = {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
             "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 2, "gap_timeout_ms": 1500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": BALANCE}],
                        "rules": rules}}
    st, body, dt = post(base, start)
    lat.append(dt)
    if st != 200:
        return [f"{sid} start -> {st} {body}"], lat

    def transfer(seq: int) -> dict:
        return {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(1, seq % 60) if seq < 60 else ts(2),
                "received_at": ts(5), "customer": CUST, "account_id": "A-1", "amount": AMOUNT,
                "rail": "NPSB", "device_id": "D-1", "geo": "Rajshahi",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-01-01"}}

    seqs = list(range(2, 2 + burst))
    sends = [transfer(s) for s in seqs] + [transfer(s) for s in random.sample(seqs, 5)]
    random.shuffle(sends)
    outs = list(pool.map(lambda e: (e["seq"], post(base, e)), sends))
    by_seq: dict[int, list] = {}
    for s, (st, b, dt) in outs:
        lat.append(dt)
        by_seq.setdefault(s, []).append((st, b))
    approved = 0
    expected_balance = BALANCE
    for s in seqs:
        answers = by_seq[s]
        if any(a != answers[0] for a in answers):
            errors.append(f"{sid} seq {s}: duplicate answers differ {answers}")
        st, b = answers[0]
        if st != 200:
            errors.append(f"{sid} seq {s}: status {st} {b}")
            continue
        if b["decision"] == "APPROVE":
            approved += 1
            expected_balance -= AMOUNT
        elif b["reason_codes"] != ["INSUFFICIENT_FUNDS"]:
            errors.append(f"{sid} seq {s}: unexpected {b}")
        if b["balance_after"] != expected_balance or b["balance_after"] < 0:
            errors.append(f"{sid} seq {s}: balance_after {b['balance_after']} != {expected_balance}")
    if approved != BALANCE // AMOUNT:
        errors.append(f"{sid}: {approved} approvals, expected {BALANCE // AMOUNT}")

    gap_seq, after = 2 + burst, 3 + burst
    st, b, dt = post(base, transfer(after))           # waits for the missing gap_seq, then gives it up
    lat.append(dt)
    if st != 200 or not (1.3 <= dt <= 7.5):
        errors.append(f"{sid} seq {after} after gap: {st} in {dt:.2f}s")
    st, b, dt = post(base, transfer(gap_seq))          # late copy of the given-up slot
    if (st, b) != (409, {"error": "STALE_SEQ"}):
        errors.append(f"{sid} late seq {gap_seq}: {st} {b}")
    end = {"session_id": sid, "seq": after + 1, "type": "SESSION_END", "ts": ts(3), "received_at": ts(3)}
    st, b, dt = post(base, end)
    lat.append(dt)
    if st != 200 or b.get("decision") != "ACK":
        errors.append(f"{sid} end: {st} {b}")
    return errors, lat


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base_url")
    ap.add_argument("--nights", type=int, default=10)
    ap.add_argument("--burst", type=int, default=30)
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    run = f"LOAD-{int(time.time())}"
    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(max_workers=args.nights * (args.burst + 5)) as pool:
        with cf.ThreadPoolExecutor(max_workers=args.nights) as nights:
            results = list(nights.map(lambda i: night(base, f"{run}-{i}", args.burst, pool),
                                      range(args.nights)))
    errors = [e for errs, _ in results for e in errs]
    lat = sorted(x for _, ls in results for x in ls)
    p50, p99 = lat[len(lat) // 2], lat[int(len(lat) * 0.99) - 1]
    print(f"{args.nights} nights x {args.burst}-request bursts, {len(lat)} timed requests in "
          f"{time.perf_counter() - t0:.1f}s; latency p50 {p50 * 1000:.0f} ms, p99 {p99 * 1000:.0f} ms, "
          f"max {lat[-1] * 1000:.0f} ms (the gap wait is ~1.5 s by design)")
    for e in errors[:20]:
        print("ERROR", e)
    ok = not errors and lat[-1] < 8
    print("LOAD TEST", "PASS" if ok else f"FAIL ({len(errors)} errors)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
