"""Ledger, ordering, idempotency and validation scenarios beyond Night 0."""
import asyncio
import copy

from tests.helpers import make_app, post

TS = "2026-12-10T{}+06:00"
CUST = {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Dhaka", "account_age_days": 100, "last_active_days": 1}
CUST2 = dict(CUST, id="C-2")


def start(sid="S-1", rules=(), default=("APPROVE", "NONE"), cap=5, gap_ms=300, balance=100000):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": TS.format("22:00:00"),
            "received_at": TS.format("22:00:00"),
            "config": {"night_start": TS.format("22:00:00"), "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": cap, "gap_timeout_ms": gap_ms,
                       "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance},
                                    {"account_id": "A-2", "customer_id": "C-2", "balance": 0}],
                       "rules": {"version": "R-1", "default": {"decision": default[0], "reason": default[1]},
                                 "rules": [{"id": i, "priority": p, "enabled": True, "text": t}
                                           for i, p, t in rules]}}}


def ev(seq, etype, hhmmss, sid="S-1", **fields):
    base = {"session_id": sid, "seq": seq, "type": etype, "ts": TS.format(hhmmss),
            "received_at": TS.format(hhmmss)}
    base.update(fields)
    return base


def transfer(seq, hhmmss, amount, payee="X-9", rail="NPSB", first_seen=None, **kw):
    return ev(seq, "TRANSFER", hhmmss, customer=CUST, account_id="A-1", amount=amount, rail=rail,
              device_id="D-1", geo="Dhaka",
              counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen}, **kw)


RULE_HOLD_BIG = ("R-H", 10, "hold big")
RULE_DECLINE_FRAUD_PAYEE = ("R-F", 5, "decline fraud payee")
COMPILED = {
    "hold big": {"when": {"fact": "event.amount", "op": "gte", "value": 10000},
                 "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
    "decline fraud payee": {"when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True},
                            "stop": True},
    "always decline": {"when": {"all": []}, "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER",
                                                      "freeze": True}, "stop": True},
}


def run(script, compiled=COMPILED):
    """script: list of waves; a wave is a list of events, or ('sleep', seconds)."""
    async def go():
        app = make_app(compiled)
        out = []
        for wave in script:
            if isinstance(wave, tuple):
                await asyncio.sleep(wave[1])
                continue
            out.append(await asyncio.gather(*(post(app, e) for e in wave)))
        return out
    return asyncio.run(go())


def test_concurrent_withdrawals_never_overspend():
    events = [transfer(s, f"22:10:{s:02d}", 30000) for s in range(2, 8)]
    (r1,), outs = run([[start(balance=100000)], events])
    assert r1[0] == 200
    approved = [b for st, b in outs if b["decision"] == "APPROVE"]
    declined = [b for st, b in outs if b["decision"] == "DECLINE"]
    assert len(approved) == 3 and len(declined) == 3
    assert all(b["reason_codes"] == ["INSUFFICIENT_FUNDS"] for b in declined)
    assert min(b["balance_after"] for b in approved) == 10000


def test_duplicate_returns_first_answer_even_after_rules_change():
    upd = ev(3, "RULES_UPDATE", "22:20:00", rules={"version": "R-2", "default": {"decision": "DECLINE",
             "reason": "NONE"}, "rules": []})
    out = run([[start()], [transfer(2, "22:10:00", 500)], [upd], [transfer(2, "22:10:00", 500)]])
    first, again = out[1][0], out[3][0]
    assert first == again and first[1]["decision"] == "APPROVE"


def test_payload_mismatch_and_received_at_ignored():
    t = transfer(2, "22:10:00", 500)
    t_late = dict(t, received_at=TS.format("22:10:09"))
    out = run([[start()], [t], [t_late], [transfer(2, "22:10:00", 501)]])
    assert out[2][0] == out[1][0]
    assert out[3][0] == (409, {"error": "PAYLOAD_MISMATCH"})


def test_gap_skips_then_stale_seq():
    out = run([[start(gap_ms=200)], [transfer(3, "22:11:00", 100)], ("sleep", 0.3),
               [transfer(2, "22:10:00", 100)]])
    assert out[1][0][0] == 200 and out[1][0][1]["balance_after"] == 99900
    assert out[2][0] == (409, {"error": "STALE_SEQ"})


def test_out_of_order_within_gap_is_reordered():
    out = run([[start(gap_ms=500)], [transfer(3, "22:11:00", 60000), transfer(2, "22:10:00", 50000)]])
    b3, b2 = out[1][0][1], out[1][1][1]
    assert b2["decision"] == "APPROVE" and b2["balance_after"] == 50000
    assert b3["decision"] == "DECLINE" and b3["reason_codes"] == ["INSUFFICIENT_FUNDS"]


def test_invalid_event_does_not_take_its_seq():
    bad = transfer(2, "22:10:00", 0)
    out = run([[start()], [bad], [transfer(2, "22:10:00", 100)]])
    assert out[1][0] == (400, {"error": "INVALID_FIELD"})
    assert out[2][0][0] == 200


def test_validation_codes():
    s = start()
    cases = []
    t = transfer(2, "22:10:00", 100)
    no_rail = copy.deepcopy(t); del no_rail["rail"]
    null_amount = dict(t, amount=None)
    str_amount = dict(t, amount="100")
    bool_amount = dict(t, amount=True)
    float_amount = dict(t, amount=1.5)
    bad_rail = dict(t, rail="SWIFT")
    bad_ts = dict(t, ts="2026-12-10 22:10:00")
    no_fs = copy.deepcopy(t); del no_fs["counterparty"]["first_seen"]
    memo_null = dict(t, memo=None)
    unknown_type = dict(t, type="WIRE")
    unknown_acc = dict(t, account_id="A-404")
    internal_unknown = copy.deepcopy(t); internal_unknown["rail"] = "INTERNAL"
    unknown_session = dict(t, session_id="S-404")
    cases = [(no_rail, "MISSING_FIELD"), (null_amount, "MISSING_FIELD"), (str_amount, "INVALID_FIELD"),
             (bool_amount, "INVALID_FIELD"), (float_amount, "INVALID_FIELD"), (bad_rail, "INVALID_FIELD"),
             (bad_ts, "INVALID_FIELD"), (no_fs, "MISSING_FIELD"), (unknown_type, "UNKNOWN_TYPE"),
             (unknown_acc, "UNKNOWN_ACCOUNT"), (internal_unknown, "UNKNOWN_ACCOUNT"),
             (unknown_session, "UNKNOWN_SESSION")]
    out = run([[s]] + [[c] for c, _ in cases] + [[memo_null]])
    for (case, code), res in zip(cases, out[1:-1]):
        assert res[0] == (400, {"error": code}), (code, res)
    assert out[-1][0][0] == 200


def test_malformed_json():
    async def go():
        app = make_app({})
        return [await post(app, b"{not json"), await post(app, b"[1,2]")]
    assert asyncio.run(go()) == [(400, {"error": "MALFORMED_JSON"})] * 2


def test_hold_capacity_per_dhaka_hour_and_verdicts():
    rules = [RULE_HOLD_BIG]
    out = run([[start(rules=rules, cap=1)],
               [transfer(2, "22:10:00", 20000)],                  # HOLD (capacity 1 used)
               [transfer(3, "22:20:00", 20000)],                  # capacity exceeded -> APPROVE
               [ev(4, "ANALYST_VERDICT", "22:25:00", ref_seq=2, verdict="FRAUD")],
               [transfer(5, "22:30:00", 20000)],                  # still exceeded this hour
               [transfer(6, "23:00:00", 20000)]])                 # new hour -> HOLD
    h, x, v, x2, h2 = [o[0][1] for o in out[1:]]
    assert h["decision"] == "HOLD" and h["balance_after"] == 80000 and h["matched_rules"] == ["R-H"]
    assert x["decision"] == "APPROVE" and x["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert x["matched_rules"] == ["R-H"] and x["balance_after"] == 60000
    assert v == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
    assert x2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and x2["balance_after"] == 60000  # 80000 released then -20000
    assert h2["decision"] == "HOLD" and h2["balance_after"] == 40000


def test_fraud_verdict_flags_payee_and_freeze():
    rules = [RULE_DECLINE_FRAUD_PAYEE]
    out = run([[start(rules=rules)],
               [transfer(2, "22:10:00", 100, payee="X-BAD")],     # approved
               [ev(3, "ANALYST_VERDICT", "22:11:00", ref_seq=2, verdict="FRAUD")],
               [transfer(4, "22:12:00", 100, payee="X-BAD")],     # confirmed fraud -> decline + freeze
               [transfer(5, "22:13:00", 100, payee="X-OK")],      # frozen
               [ev(6, "SALARY_CREDIT", "22:14:00", customer=CUST, account_id="A-1", amount=1000,
                   source="Acme")]])
    ok, ack, dec, frozen, sal = [o[0][1] for o in out[1:]]
    assert ok["decision"] == "APPROVE" and ok["facts"] == {"counterparty.confirmed_fraud": False}
    assert dec["decision"] == "DECLINE" and dec["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert dec["facts"] == {"counterparty.confirmed_fraud": True}
    assert frozen["reason_codes"] == ["ACCOUNT_FROZEN"] and frozen["matched_rules"] == []
    assert sal["decision"] == "APPROVE" and sal["balance_after"] == 99900 + 1000


def test_internal_transfer_credit_and_legit_capture():
    rules = [RULE_HOLD_BIG]
    out = run([[start(rules=rules)],
               [transfer(2, "22:10:00", 500, payee="A-2", rail="INTERNAL")],     # approve, credit A-2
               [transfer(3, "22:11:00", 20000, payee="A-2", rail="INTERNAL")],   # hold
               [ev(4, "ANALYST_VERDICT", "22:12:00", ref_seq=3, verdict="LEGIT")],
               [ev(5, "ANALYST_VERDICT", "22:13:00", ref_seq=3, verdict="FRAUD")],  # already resolved
               [ev(6, "TRANSFER", "22:14:00", customer=CUST2, account_id="A-2", amount=20500, rail="NPSB",
                   device_id="D-2", geo="Dhaka",
                   counterparty={"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-01-01"})]])
    a, h = out[1][0][1], out[2][0][1]
    assert a["balance_after"] == 99500 and h["balance_after"] == 79500
    last = out[5][0][1]
    assert last["decision"] == "HOLD" and last["balance_after"] == 0  # A-2 had 500 + 20000


def test_sessions_are_isolated():
    a, b = start("S-A"), start("S-B", balance=5)
    out = run([[a, b], [transfer(2, "22:10:00", 100, sid="S-A") | {"session_id": "S-A"},
                        transfer(2, "22:10:00", 100) | {"session_id": "S-B"}]])
    ra, rb = out[1][0][1], out[1][1][1]
    assert ra["decision"] == "APPROVE" and rb["reason_codes"] == ["INSUFFICIENT_FUNDS"]


def test_compile_failure_422_keeps_previous_rules_and_duplicate_repeats():
    upd = ev(3, "RULES_UPDATE", "22:20:00", rules={"version": "R-2", "default": {"decision": "APPROVE",
             "reason": "NONE"}, "rules": [{"id": "R-X", "priority": 1, "enabled": True, "text": "unknown"}]})
    out = run([[start(rules=[("R-D", 1, "always decline")])], [upd], [upd],
               [transfer(4, "22:21:00", 100)]])
    assert out[1][0] == (422, {"error": "COMPILATION_FAILED"}) == out[2][0]
    assert out[3][0][1]["decision"] == "DECLINE" and out[3][0][1]["matched_rules"] == ["R-D"]


def test_failed_start_uses_default():
    s = start(rules=[("R-X", 1, "unknown")], default=("HOLD", "NONE"))
    out = run([[s], [transfer(2, "22:10:00", 100)]])
    assert out[0][0] == (422, {"error": "COMPILATION_FAILED"})
    body = out[1][0][1]
    assert body["decision"] == "HOLD" and body["matched_rules"] == [] and body["facts"] == {}


# ---- regressions from the ECC review agents -------------------------------------------

def test_duplicate_while_rules_compile_shares_the_answer_and_night_continues():
    import time
    from app.compiler import StaticCompiler

    class Slow(StaticCompiler):
        async def compile_rule_raw(self, text, deadline, feedback=None):
            await asyncio.sleep(0.4)
            return await super().compile_rule_raw(text, deadline, feedback)

    upd = ev(3, "RULES_UPDATE", "22:20:00", rules={"version": "R-2", "default": {"decision": "APPROVE",
             "reason": "NONE"}, "rules": [{"id": "R-H", "priority": 1, "enabled": True, "text": "hold big"}]})

    async def go():
        app = make_app(compiler=Slow(COMPILED))
        await post(app, start(gap_ms=1500))
        await post(app, transfer(2, "22:10:00", 100))
        first = asyncio.create_task(post(app, upd))
        await asyncio.sleep(0.1)                      # update is now being compiled
        t0 = time.monotonic()
        dup = await post(app, upd)                    # grader retry of the same event
        dup_wait = time.monotonic() - t0
        orig = await first
        nxt = await post(app, transfer(4, "22:21:00", 20000))
        sess = app.state.manager.sessions["S-1"]
        return orig, dup, dup_wait, nxt, sess
    orig, dup, dup_wait, nxt, sess = asyncio.run(go())
    assert orig == dup == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    assert dup_wait < 0.8                              # old code stalled a full gap (1.5 s)
    assert nxt[1]["decision"] == "HOLD" and nxt[1]["matched_rules"] == ["R-H"]
    assert sess.next_seq == 5 and not sess.buffer and not sess.skipped
    assert [e["seq"] for e in sess.history] == [1, 2, 3, 4]


def test_http_edge_cases_always_answer_json():
    from app.asgi_client import asgi_call

    async def go():
        app = make_app({})
        return [await post(app, b"[" * 100000),
                await post(app, b"x" * 1_000_001),
                await asgi_call(app, "HEAD", "/health"),
                await asgi_call(app, "GET", "/decide"),
                await asgi_call(app, "GET", "/nope"),
                await asgi_call(app, "POST", "/decide/", b"{}")]
    deep, huge, head, get_decide, nope, slash = asyncio.run(go())
    assert deep == (400, {"error": "MALFORMED_JSON"}) == huge
    assert head[0] == 200
    assert get_decide == (405, {"error": "METHOD_NOT_ALLOWED"})
    assert nope == (404, {"error": "NOT_FOUND"})
    assert slash == (400, {"error": "MISSING_FIELD"})


def test_unverified_translation_is_not_cached(monkeypatch):
    from app.compiler import Compiler
    monkeypatch.setattr(Compiler, "use_fallback", False)  # isolate the LLM path
    text = "Hold it as mule activity and keep checking the rest when the amount is 5 or more."
    calls = []

    class Wrong(Compiler):
        async def compile_rule_raw(self, text, deadline, feedback=None):
            calls.append(1)
            return {"when": {"fact": "event.amount", "op": "gte", "value": 6}, "decision": "HOLD",
                    "reason": "MULE_ACTIVITY", "freeze": False, "stop": False}

    async def go():
        import time as _t
        c = Wrong()
        await c.compile_text(text, _t.monotonic() + 5)
        await c.compile_text(text, _t.monotonic() + 5)
        return c
    c = asyncio.run(go())
    assert text not in c.cache and len(calls) == 6      # 2 parallel + 1 re-ask, twice; nothing cached


def test_ended_nights_are_released_after_ttl():
    import app.sessions as S
    end = ev(2, "SESSION_END", "22:30:00")

    async def go():
        app = make_app(COMPILED)
        await post(app, start("S-OLD"))
        await post(app, dict(end, session_id="S-OLD"))
        dup = await post(app, dict(end, session_id="S-OLD"))         # duplicate still answered
        old = S.SESSION_TTL_S
        S.SESSION_TTL_S = -1
        try:
            await post(app, start("S-NEW"))                          # triggers the sweep
        finally:
            S.SESSION_TTL_S = old
        return dup, set(app.state.manager.sessions)
    dup, live = asyncio.run(go())
    assert dup[0] == 200 and live == {"S-NEW"}
