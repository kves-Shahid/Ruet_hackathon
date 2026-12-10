"""Per-session ordering, idempotency, state and the money pipeline.

One asyncio event loop owns all state. Each session has one pump task that
processes buffered events strictly in ``seq`` order; request handlers only
validate, enqueue and await their event's future, so intake stays responsive
while a gap timer or a rule compilation is pending.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field

from . import engine
from .compiler import CompileFailed, Compiler
from .features import compute_feature, getpath
from .keywords import FEATURES, IN_TYPES, OUT_TYPES, is_feature_shaped, is_graded_fact
from .timeutil import dhaka, dhaka_hour_key, epoch, parse_date
from .validation import Invalid, validate

log = logging.getLogger("nightwatch.sessions")
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
REQUEST_BUDGET_S = 7.5      # answer every request inside the grader's 8 s
import os as _os
SESSION_TTL_S = float(_os.environ.get("NW_SESSION_TTL_S", "7200"))  # keep ended nights 2 h
COMPILE_BUDGET_S = 6.0      # measured from the rules event's arrival


def canonical(event: dict) -> str:
    """Payload identity for duplicate detection; received_at plays no role."""
    return json.dumps({k: v for k, v in event.items() if k != "received_at"},
                      sort_keys=True, separators=(",", ":"))


@dataclass
class Pending:
    event: dict
    payload: str
    arrived: float
    future: asyncio.Future
    compile_task: asyncio.Task | None = None


@dataclass
class Session:
    session_id: str
    accounts: dict[str, str]                      # account_id -> customer_id
    balances: dict[str, int]
    hold_capacity: int
    gap_timeout_s: float
    default: dict
    rules: list[dict] | None = None               # compiled live ruleset
    next_seq: int = 1
    buffer: dict[int, Pending] = field(default_factory=dict)
    results: dict[int, tuple[int, dict]] = field(default_factory=dict)
    payloads: dict[int, str] = field(default_factory=dict)
    skipped: set[int] = field(default_factory=set)
    history: list[dict] = field(default_factory=list)
    processed: dict[int, dict] = field(default_factory=dict)
    holds: dict[int, dict] = field(default_factory=dict)
    hold_used: dict[str, int] = field(default_factory=dict)
    frozen: set[str] = field(default_factory=set)
    fraud_payees: set[str] = field(default_factory=set)
    arrival: asyncio.Event = field(default_factory=asyncio.Event)
    pump_task: asyncio.Task | None = None
    current: Pending | None = None                # event being processed right now
    ended_at: float | None = None                 # monotonic time SESSION_END was processed


class Manager:
    def __init__(self, compiler: Compiler):
        self.compiler = compiler
        self.sessions: dict[str, Session] = {}

    # ------------------------------------------------------------------ intake
    async def handle(self, event: object) -> tuple[int, dict]:
        arrived = time.monotonic()
        try:
            validate(event)
        except Invalid as exc:
            return exc.status, {"error": exc.code}
        assert isinstance(event, dict)
        sid, seq = event["session_id"], event["seq"]
        sess = self.sessions.get(sid)
        if sess is None:
            if event["type"] != "SESSION_START":
                return 400, {"error": "UNKNOWN_SESSION"}
            sess = self._new_session(event)
        err = self._account_error(sess, event)
        if err:
            return 400, {"error": err}

        payload = canonical(event)
        if seq in sess.results:
            if sess.payloads[seq] != payload:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return sess.results[seq]
        in_flight = sess.buffer.get(seq) or (
            sess.current if sess.current is not None and sess.current.event["seq"] == seq else None)
        if in_flight is not None:
            pending = in_flight
            if pending.payload != payload:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await self._await(pending.future, arrived)
        if seq < sess.next_seq or seq in sess.skipped:
            return 409, {"error": "STALE_SEQ"}

        pending = Pending(event, payload, arrived, asyncio.get_running_loop().create_future())
        if event["type"] in ("SESSION_START", "RULES_UPDATE"):
            ruleset = event["config"]["rules"] if event["type"] == "SESSION_START" else event["rules"]
            # Compilation depends only on the text, so it starts now, even while
            # this event waits for its turn behind a gap.
            pending.compile_task = asyncio.create_task(
                self.compiler.compile_ruleset(ruleset, deadline=arrived + COMPILE_BUDGET_S))
        sess.buffer[seq] = pending
        sess.arrival.set()
        if sess.pump_task is None or sess.pump_task.done():
            sess.pump_task = asyncio.create_task(self._pump(sess))
        return await self._await(pending.future, arrived)

    async def _await(self, fut: asyncio.Future, arrived: float) -> tuple[int, dict]:
        remaining = max(0.05, REQUEST_BUDGET_S - (time.monotonic() - arrived))
        try:
            return await asyncio.wait_for(asyncio.shield(fut), remaining)
        except asyncio.TimeoutError:
            return 503, {"error": "TIMEOUT"}

    def _evict_ended(self) -> None:
        """Release nights that ended long ago (memory over a 4-day evaluation)."""
        now = time.monotonic()
        for sid in [k for k, v in self.sessions.items()
                    if v.ended_at is not None and now - v.ended_at > SESSION_TTL_S and not v.buffer]:
            del self.sessions[sid]

    def _new_session(self, start: dict) -> Session:
        self._evict_ended()
        cfg = start["config"]
        sess = Session(
            session_id=start["session_id"],
            accounts={a["account_id"]: a["customer_id"] for a in cfg["accounts"]},
            balances={a["account_id"]: a["balance"] for a in cfg["accounts"]},
            hold_capacity=cfg["hold_capacity_per_hour"],
            gap_timeout_s=cfg["gap_timeout_ms"] / 1000.0,
            default=cfg["rules"]["default"],
        )
        self.sessions[sess.session_id] = sess
        return sess

    @staticmethod
    def _account_error(sess: Session, event: dict) -> str | None:
        if event["type"] in OUT_TYPES + IN_TYPES:
            if event["account_id"] not in sess.accounts:
                return "UNKNOWN_ACCOUNT"
            if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL" \
                    and event["counterparty"]["account_id"] not in sess.accounts:
                return "UNKNOWN_ACCOUNT"
        return None

    # -------------------------------------------------------------- ordering
    async def _pump(self, sess: Session) -> None:
        gap_deadline: float | None = None
        while True:
            if sess.next_seq in sess.buffer:
                gap_deadline = None
                pending = sess.buffer.pop(sess.next_seq)
                sess.current = pending
                try:
                    result = await self._process(sess, pending)
                except Exception as exc:  # never wedge a night on one event
                    log.exception("event %s/%s failed", sess.session_id, pending.event["seq"])
                    result = (500, {"error": "INTERNAL", "detail": repr(exc)[:200]})
                seq = pending.event["seq"]
                sess.results[seq] = result
                sess.payloads[seq] = pending.payload
                sess.current = None
                if not pending.future.done():
                    pending.future.set_result(result)
                sess.next_seq += 1
                continue
            if not sess.buffer:
                return
            # A later event waits for a missing predecessor: wait for the gap.
            for stale in [k for k in sess.buffer if k < sess.next_seq]:
                sess.buffer.pop(stale)  # defensive: never rewind the night
            if not sess.buffer:
                return
            now = time.monotonic()
            if gap_deadline is None:
                # The gap is measured from when the earliest waiting event arrived, so
                # time spent on a compile in front of it counts towards its 8 s.
                gap_deadline = min(p.arrived for p in sess.buffer.values()) + sess.gap_timeout_s
            if now < gap_deadline:
                sess.arrival.clear()
                try:
                    await asyncio.wait_for(sess.arrival.wait(), gap_deadline - now)
                except asyncio.TimeoutError:
                    pass
                continue
            # Gap expired: give up every missing slot below the earliest waiting event.
            first = min(sess.buffer)
            for s in range(sess.next_seq, first):
                sess.skipped.add(s)
            sess.next_seq = first
            gap_deadline = None

    # ------------------------------------------------------------ processing
    async def _process(self, sess: Session, pending: Pending) -> tuple[int, dict]:
        event = pending.event
        etype = event["type"]
        try:
            if etype in ("SESSION_START", "RULES_UPDATE"):
                return await self._install_rules(sess, pending)
            if etype in IN_TYPES:
                return 200, self._money_in(sess, event)
            if etype in OUT_TYPES:
                return 200, self._money_out(sess, event)
            if etype == "ANALYST_VERDICT":
                self._verdict(sess, event)
            if etype == "SESSION_END":
                sess.ended_at = time.monotonic()
            return 200, dict(ACK)
        finally:
            sess.history.append(event)
            sess.processed[event["seq"]] = event

    async def _install_rules(self, sess: Session, pending: Pending) -> tuple[int, dict]:
        try:
            compiled = await pending.compile_task  # type: ignore[misc]
        except CompileFailed:
            # SESSION_START: night exists with no rules (default applies).
            # RULES_UPDATE: previous ruleset stays in force.
            return 422, {"error": "COMPILATION_FAILED"}
        ruleset = pending.event["config"]["rules"] if pending.event["type"] == "SESSION_START" \
            else pending.event["rules"]
        sess.rules = compiled
        sess.default = ruleset["default"]
        return 200, dict(ACK)

    def _money_in(self, sess: Session, event: dict) -> dict:
        acc = event["account_id"]
        sess.balances[acc] += event["amount"]
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": sess.balances[acc],
                "explanation": f"APPROVE: incoming {event['type']} of {event['amount']} credited to {acc}."}

    def _money_out(self, sess: Session, event: dict) -> dict:
        acc, amount = event["account_id"], event["amount"]
        if acc in sess.frozen:
            return self._system(sess, acc, "ACCOUNT_FROZEN", f"account {acc} is frozen")
        if sess.balances[acc] < amount:
            return self._system(sess, acc, "INSUFFICIENT_FUNDS",
                                f"available balance {sess.balances[acc]} is lower than {amount}")

        get = self._fact_getter(sess, event)
        rules = sess.rules or []
        matched = engine.select_rules(rules, get)
        decision, reasons = engine.combine(matched, sess.default)
        matched_ids = [r["id"] for r in matched]

        # facts: every feature / built-in read by an enabled rule of the live ruleset
        facts: dict[str, object] = {}
        for r in engine.ordered(rules):
            for name in engine.facts_read(r.get("when")):
                if (is_graded_fact(name) or is_feature_shaped(name)) and name not in facts:
                    v = get(name)
                    facts[name] = None if v is engine.MISSING else v

        rule_decision = decision
        hour = dhaka_hour_key(event["ts"])
        if decision == "HOLD":
            if sess.hold_used.get(hour, 0) >= sess.hold_capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                sess.hold_used[hour] = sess.hold_used.get(hour, 0) + 1

        actions = []
        if decision == "DECLINE" and any(
                r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched):
            actions = [{"type": "FREEZE", "account_id": acc}]
            sess.frozen.add(acc)

        if decision == "APPROVE":
            sess.balances[acc] -= amount
            if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
                sess.balances[event["counterparty"]["account_id"]] += amount
        elif decision == "HOLD":
            sess.balances[acc] -= amount
            sess.holds[event["seq"]] = {"account": acc, "amount": amount, "open": True, "event": event}

        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                "actions": actions, "balance_after": sess.balances[acc], "facts": facts,
                "explanation": explain(decision, rule_decision, reasons, matched_ids, facts, actions)}

    @staticmethod
    def _system(sess: Session, acc: str, code: str, why: str) -> dict:
        return {"decision": "DECLINE", "reason_codes": [code], "matched_rules": [], "actions": [],
                "balance_after": sess.balances[acc], "explanation": f"DECLINE ({code}): {why}."}

    def _verdict(self, sess: Session, event: dict) -> None:
        ref = event["ref_seq"]
        target = sess.processed.get(ref)
        if target is None or ref >= event["seq"]:
            return  # never processed, given up, or still in the future
        hold = sess.holds.get(ref)
        if hold and hold["open"] and sess.results.get(ref, (0, {}))[1].get("decision") == "HOLD":
            hold["open"] = False
            if event["verdict"] == "FRAUD":
                sess.balances[hold["account"]] += hold["amount"]          # released
            else:
                ev = hold["event"]                                          # captured
                if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
                    sess.balances[ev["counterparty"]["account_id"]] += hold["amount"]
        if event["verdict"] == "FRAUD" and target["type"] == "TRANSFER":
            sess.fraud_payees.add(target["counterparty"]["account_id"])

    # ------------------------------------------------------------------ facts
    def _fact_getter(self, sess: Session, event: dict):
        cache: dict[str, object] = {}
        history = sess.history

        def get(name: str):
            if name not in cache:
                cache[name] = self._fact(sess, history, event, name)
            return cache[name]
        return get

    @staticmethod
    def _fact(sess: Session, history: list[dict], event: dict, name: str):
        M = engine.MISSING
        if name.startswith("event."):
            v = getpath(event, name[len("event."):])
            return M if v is None else v
        if name in FEATURES:
            v = compute_feature(name, history, event)
            return M if v is None else v
        etype = event["type"]
        if name == "account.balance":
            return sess.balances[event["account_id"]]
        if name == "txn.hour":
            return dhaka(event["ts"]).hour
        if name == "txn.geo_is_home":
            if "geo" not in event or event["geo"] is None:
                return M
            return event["geo"] == event["customer"]["home_geo"]
        if name == "txn.amount_pct_of_monthly_avg":
            return event["amount"] * 100 // max(1, event["customer"]["avg_monthly_out"])
        if etype != "TRANSFER":
            return M
        cp = event["counterparty"]
        if name == "counterparty.is_new":
            return cp["first_seen"] is None
        if name == "counterparty.first_seen_days":
            d = parse_date(cp["first_seen"]) if cp["first_seen"] is not None else None
            return M if d is None else (dhaka(event["ts"]).date() - d).days
        if name == "counterparty.confirmed_fraud":
            return cp["account_id"] in sess.fraud_payees
        if name == "counterparty.mins_since_beneficiary_add":
            cust, payee = event["customer"]["id"], cp["account_id"]
            last = None
            for e in history:
                if e.get("type") == "BENEFICIARY_ADD" and getpath(e, "customer.id") == cust \
                        and getpath(e, "beneficiary.account_id") == payee:
                    last = e
            if last is None:
                return M
            return (epoch(event["ts"]) - epoch(last["ts"])) // 60
        return M


def _fmt(v: object) -> str:
    return json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v


def explain(decision, rule_decision, reasons, matched_ids, facts, actions) -> str:
    who = ", ".join(matched_ids) if matched_ids else "default"
    head = f"{decision} by {who} ({', '.join(reasons)})"
    if rule_decision == "HOLD" and decision == "APPROVE":
        head = f"APPROVE: rules said HOLD by {who} but this hour's analyst capacity is used up"
    fact_txt = ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
    out = head + (f"; facts: {fact_txt}" if fact_txt else "")
    if actions:
        out += f"; account {actions[0]['account_id']} frozen"
    return out + "."
