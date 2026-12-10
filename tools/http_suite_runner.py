"""Replay Night Watch suites against a running service.
usage: python tests/run_suite.py BASE_URL file.json [file2.json ...] [--par 40]
"""
import asyncio, json, sys, time, collections
import httpx

def cmp(exp, got, path=""):
    errs = []
    for k, v in exp.items():
        if k == "explanation":
            if not isinstance(got.get(k), str) or not got.get(k):
                errs.append(path + k)
            continue
        g = got.get(k)
        if k == "facts":
            g = g or {}
            for fk, fv in (v or {}).items():
                if fk.startswith("f.unknown") or fk not in g and fv is None:
                    continue
                if g.get(fk) != fv or type(g.get(fk)) != type(fv):
                    errs.append(f"facts.{fk}: exp {fv!r} got {g.get(fk)!r}")
            continue
        if k == "balance_after" and v is None and g is None:
            continue
        if g != v:
            errs.append(f"{k}: exp {v!r} got {g!r}")
    return errs

async def run_case(client, base, case, stats, fails):
    dl = {d.get("delivery_id", str(i)): d for i, d in enumerate(case["deliveries"])}
    execution = case.get("execution")
    if not execution:  # organizer sample format
        execution = []
        ds = case["deliveries"]
        i = 0
        while i < len(ds):
            if ds[i]["wave"] == "ooo":
                j = i
                while j < len(ds) and ds[j]["wave"] == "ooo" and ds[j].get("block") == ds[i].get("block"):
                    j += 1
                execution.append({"mode": "concurrent", "delivery_ids": [str(k) for k in range(i, j)], "stagger_ms": 20})
                i = j
            else:
                execution.append({"mode": "sequential", "delivery_ids": [str(i)]}); i += 1
        dl = {str(i): d for i, d in enumerate(ds)}
    async def send(d):
        body = d["raw_body"] if "raw_body" in d else json.dumps(d["event"])
        try:
            r = await client.post(base + "/decide", content=body.encode() if isinstance(body, str) else body,
                                  headers={"content-type": "application/json"}, timeout=8)
            try:
                return r.status_code, r.json()
            except Exception:
                return r.status_code, {}
        except Exception as e:
            return 0, {"error": "TIMEOUT/" + type(e).__name__}
    first = {}
    for st in execution:
        if st["mode"] == "sleep":
            await asyncio.sleep(st["delay_ms"] / 1000); continue
        ids = st["delivery_ids"]
        if st["mode"] == "sequential":
            res = [await send(dl[i]) for i in ids]
        else:
            tasks = []
            for i in ids:
                tasks.append(asyncio.create_task(send(dl[i])))
                await asyncio.sleep(st.get("stagger_ms", 0) / 1000)
            res = await asyncio.gather(*tasks)
        for i, (status, body) in zip(ids, res):
            d = dl[i]
            errs = []
            if status != d["status"]:
                errs.append(f"status exp {d['status']} got {status} {body}")
            else:
                errs += cmp(d["body"], body)
            stats["checks"] += 1
            if errs:
                stats["fail"] += 1
                fails.append((case.get("case_id", case.get("night")), case.get("category", ""), i, errs[:4]))
    return

async def main():
    base = sys.argv[1].rstrip("/")
    files = [a for a in sys.argv[2:] if not a.startswith("--")]
    par = 60
    cases = []
    for f in files:
        d = json.load(open(f))
        if "cases" in d:
            cases += d["cases"]
            if d.get("original_sample"):
                o = d["original_sample"]; o = o if "deliveries" in o else o.get("night", o)
        else:
            cases.append(d)
    stats = collections.Counter()
    fails = []
    sem = asyncio.Semaphore(par)
    t0 = time.time()
    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=200)) as client:
        async def one(c):
            async with sem:
                await run_case(client, base, c, stats, fails)
        await asyncio.gather(*(one(c) for c in cases))
    bycat = collections.Counter(f[1] for f in fails)
    print(json.dumps({"cases": len(cases), "deliveries": stats["checks"], "failed": stats["fail"],
                      "pass_rate": round(100 * (1 - stats["fail"] / max(1, stats["checks"])), 2),
                      "seconds": round(time.time() - t0, 1), "fail_by_category": bycat}, indent=1))
    for f in fails[:40]:
        print(f)

asyncio.run(main())
