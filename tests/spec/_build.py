"""Small builders for spec-derived tests (Problem Statement §7, Rule Language §1).

Only the specification is used here; nothing from app/ is imported.
"""
import copy
import itertools

_rule_counter = itertools.count(1)


def T(hh, mm, ss=0, day=10):
    """Dhaka timestamp on December `day`, 2026."""
    return f"2026-12-{day:02d}T{hh:02d}:{mm:02d}:{ss:02d}+06:00"


def customer(cid="C-1", segment="SALARIED", age_band="26-35", avg=30000,
             home="Rajshahi", account_age_days=1460, last_active_days=1):
    return {"id": cid, "segment": segment, "age_band": age_band,
            "account_age_days": account_age_days,
            "last_active_days": last_active_days,
            "avg_monthly_out": avg, "home_geo": home}


def env(sid, seq, typ, ts, **fields):
    ev = {"session_id": sid, "seq": seq, "type": typ, "ts": ts, "received_at": ts}
    ev.update(fields)
    return ev


def ruleset(rules=(), default=("APPROVE", "NONE"), version="V-1"):
    return {"version": version,
            "default": {"decision": default[0], "reason": default[1]},
            "rules": list(rules)}


def rule(rid, text, priority=10, enabled=True):
    return {"id": rid, "priority": priority, "enabled": enabled, "text": text}


def compiled(when, decision="APPROVE", reason="NONE", freeze=False, stop=False):
    return {"when": when,
            "then": {"decision": decision, "reason": reason, "freeze": freeze},
            "stop": stop}


class Rules:
    """Collects (rule JSON, compiled form) pairs; rule texts are unique strings."""

    def __init__(self):
        self.compiled = {}

    def add(self, rid, when, decision="APPROVE", reason="NONE", freeze=False,
            stop=False, priority=10, enabled=True):
        text = f"spoken rule #{next(_rule_counter)} ({rid})"
        self.compiled[text] = compiled(when, decision, reason, freeze, stop)
        return rule(rid, text, priority, enabled)


def leaf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


ALWAYS = {"all": []}
NEVER = {"any": []}


def start(sid, accounts, rules_obj, cap=5, gap=1500, ts=None):
    """accounts: list of (account_id, customer_id, balance)."""
    return env(sid, 1, "SESSION_START", ts or T(22, 0), config={
        "night_start": T(22, 0),
        "night_end": T(4, 0, day=11),
        "hold_capacity_per_hour": cap,
        "gap_timeout_ms": gap,
        "accounts": [{"account_id": a, "customer_id": c, "balance": b}
                     for a, c, b in accounts],
        "rules": rules_obj,
    })


def rules_update(sid, seq, ts, rules_obj):
    return env(sid, seq, "RULES_UPDATE", ts, rules=rules_obj)


def transfer(sid, seq, ts, amount, acct="A-1", cid="C-1", to="X-9", rail="NPSB",
             first_seen=None, device="D-1", geo="Dhaka", memo="rent",
             cust=None, **extra):
    ev = env(sid, seq, "TRANSFER", ts,
             customer=cust or customer(cid), account_id=acct, amount=amount,
             rail=rail, device_id=device, geo=geo,
             counterparty={"account_id": to, "bank": "Some Bank",
                           "name": "Payee", "first_seen": first_seen},
             memo=memo)
    ev.update(extra)
    return ev


def cashout(sid, seq, ts, amount, acct="A-1", cid="C-1", agent="AG-1",
            geo="Dhaka", memo=None, cust=None):
    ev = env(sid, seq, "MFS_CASHOUT", ts, customer=cust or customer(cid),
             account_id=acct, amount=amount, agent_id=agent, geo=geo)
    if memo is not None:
        ev["memo"] = memo
    return ev


def card(sid, seq, ts, amount, acct="A-1", cid="C-1", card_id="K-1",
         entry_mode="ONLINE", cust=None):
    return env(sid, seq, "CARD_TXN", ts, customer=cust or customer(cid),
               account_id=acct, amount=amount, card_id=card_id,
               merchant={"id": "M-1", "category": "GROCERY", "country": "BD"},
               entry_mode=entry_mode)


def bill(sid, seq, ts, amount, acct="A-1", cid="C-1", cust=None):
    return env(sid, seq, "BILL_PAY", ts, customer=cust or customer(cid),
               account_id=acct, amount=amount, biller_category="ELECTRICITY")


def salary(sid, seq, ts, amount, acct="A-1", cid="C-1"):
    return env(sid, seq, "SALARY_CREDIT", ts, customer=customer(cid),
               account_id=acct, amount=amount, source="ACME Ltd")


def remit(sid, seq, ts, amount, acct="A-1", cid="C-1"):
    return env(sid, seq, "REMITTANCE_IN", ts, customer=customer(cid),
               account_id=acct, amount=amount, source_country="MY")


def login(sid, seq, ts, success, cid="C-1", device="D-1", geo="Dhaka"):
    return env(sid, seq, "LOGIN", ts, customer=customer(cid), device_id=device,
               geo=geo, success=success)


def sim_swap(sid, seq, ts, cid="C-1"):
    return env(sid, seq, "SIM_SWAP", ts, customer=customer(cid))


def device_change(sid, seq, ts, cid="C-1", old="D-1", new="D-2"):
    return env(sid, seq, "DEVICE_CHANGE", ts, customer=customer(cid),
               old_device_id=old, new_device_id=new)


def password_reset(sid, seq, ts, cid="C-1", device="D-1", method="SMS_OTP"):
    return env(sid, seq, "PASSWORD_RESET", ts, customer=customer(cid),
               device_id=device, method=method)


def beneficiary_add(sid, seq, ts, cid="C-1", acct="X-9"):
    return env(sid, seq, "BENEFICIARY_ADD", ts, customer=customer(cid),
               beneficiary={"account_id": acct, "bank": "Some Bank", "name": "Payee"})


def verdict(sid, seq, ts, ref_seq, v):
    return env(sid, seq, "ANALYST_VERDICT", ts, ref_seq=ref_seq, verdict=v)


def session_end(sid, seq, ts):
    return env(sid, seq, "SESSION_END", ts)


ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def assert_ack(status, body):
    assert status == 200, body
    for k, v in ACK.items():
        assert body.get(k) == v, (k, body)
    assert body.get("balance_after") is None, body
    assert body.get("facts") in (None, {}), body


def assert_body(status, body, decision, reasons, matched=(), actions=(),
                balance=None, facts=None):
    assert status == 200, body
    assert body.get("decision") == decision, body
    assert body.get("reason_codes") == list(reasons), body
    assert body.get("matched_rules") == list(matched), body
    assert body.get("actions") == list(actions), body
    if balance is not None:
        assert body.get("balance_after") == balance, body
        assert type(body.get("balance_after")) is int, body
    if facts is not None:
        assert body.get("facts") == facts, body


def assert_error(status, body, code_status, code):
    assert status == code_status, (status, body)
    assert isinstance(body, dict) and body.get("error") == code, body


def freeze(acct="A-1"):
    return [{"type": "FREEZE", "account_id": acct}]


def deep(ev):
    return copy.deepcopy(ev)
