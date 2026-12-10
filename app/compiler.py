"""English rule -> compiled rule, via Groq, verified by the deterministic prober.

Compilation depends only on a rule's text, so results are cached by text and
shared between concurrent requests. Each rule is compiled independently and in
parallel. A rule that still cannot be compiled is left out (it never matches);
only when no enabled rule compiles does the ruleset fail with 422, because the
expected answer is always the ACK (Rule Language §1.8).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from typing import Callable

from . import prober
from .keywords import (ALL_FACTS, BUILTINS, DECISIONS, is_feature_shaped, EVENT_FIELDS, FEATURES,
                       OPERATORS, REASONS, UNDEFINED)

log = logging.getLogger("nightwatch.compiler")
# Groq calls get their own threads so nothing else (e.g. the Qwen auditor) can
# hold up a compile that has an 8-second request behind it.
_GROQ_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=32, thread_name_prefix="groq")
# Local Qwen runs on the CPU and answers one request at a time; it gets its own small
# pool so a slow local model can never make Groq calls wait for a thread.
_QWEN_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="qwen")
_QWEN_BUSY = {"n": 0}
COMPILER_VERSION = "nw-compiler-1"


class CompileFailed(Exception):
    pass


class Compiler:
    """Base class: ruleset orchestration, caching, verification."""

    verify = True  # run the deterministic prober and repair on every translation

    def __init__(self, on_compiled: Callable[[str, dict, dict], None] | None = None):
        self.cache: dict[str, dict] = {}
        self.inflight: dict[str, asyncio.Task] = {}
        self.on_compiled = on_compiled
        self.sources: dict[str, int] = {}   # which model produced each installed translation
        self.source_of: dict[str, str] = {}
        self.report_of: dict[str, dict] = {}

    async def compile_rule_raw(self, text: str, deadline: float, feedback: str | None = None) -> dict:
        raise NotImplementedError

    async def compile_text(self, text: str, deadline: float) -> dict:
        if text in self.cache:
            return self.cache[text]
        task = self.inflight.get(text)
        if task is None or task.done():
            task = asyncio.create_task(self._compile_verified(text, deadline))
            self.inflight[text] = task
            task.add_done_callback(lambda t, k=text: self._finished(k, t))
        rule, verified = await asyncio.shield(task)
        return rule

    def _finished(self, text: str, task: asyncio.Task) -> None:
        if self.inflight.get(text) is task:
            self.inflight.pop(text, None)
        if task.cancelled() or task.exception() is not None:
            return
        rule, verified = task.result()
        if verified:  # an unverified translation is used once, never cached
            self.cache[text] = rule

    parallel = int(os.environ.get("NW_PARALLEL_TRANSLATIONS", "2"))

    def _check(self, text: str, rule: dict, confirm_undefined: bool) -> tuple[dict, prober.ProbeReport, dict]:
        """Deterministic checks; returns (repaired rule, report, problems for feedback)."""
        if not self.verify:
            return rule, prober.ProbeReport(ok=True), {}
        fixed, report = prober.repair(text, rule)
        unknown = unknown_facts(fixed)
        undefined = UNDEFINED in _all_facts(fixed["when"])  # feature-shaped undefined names need no re-ask
        if unknown:
            report.ok = False
            report.failures.append({"problem": f"unknown keywords {unknown}"})
        elif undefined and confirm_undefined:
            report.ok = False
            report.failures.append({"problem": "UNDEFINED used"})
        return fixed, report, {"unknown": unknown, "undefined": undefined}

    @staticmethod
    def _feedback(text: str, report: prober.ProbeReport, problems: dict) -> str:
        notes = []
        boundary = [f for f in report.failures if "number" in f]
        if boundary:
            notes.append("These boundary checks failed: " + json.dumps(boundary)[:600]
                         + ' Remember: "X or more"/"at least X" is gte, "more than X" is gt, '
                           '"X or less"/"no more than X" is lte, "less than X" is lt.')
        negation = [f["problem"] for f in report.failures if str(f.get("problem", "")).startswith("negation")]
        if negation:
            notes.append(" ".join(negation) + ".")
        if problems.get("unknown"):
            notes.append(f"These are not keywords: {problems['unknown']}. Use exactly one listed keyword "
                         "(built-in facts have no 'f.' prefix; event fields start with 'event.').")
        if problems.get("undefined") and not problems.get("unknown"):
            hint = window_hints(text)
            notes.append("You used UNDEFINED. Check the keyword table again: use UNDEFINED only if "
                         "no keyword's meaning fits exactly."
                         + (f" Features with the window the text mentions: {hint}." if hint else ""))
        return " ".join(notes) + " Answer again with the full JSON."

    async def _one(self, text: str, deadline: float, feedback: str | None, source: str = "groq") -> dict:
        remaining = deadline - time.monotonic()
        if source == "qwen":
            raw = await asyncio.wait_for(qwen_translate(self, text, deadline), remaining)  # type: ignore[arg-type]
        elif source == "groq-fast":
            raw = await asyncio.wait_for(self.compile_rule_raw(text, deadline, feedback, effort="low"), remaining)
        else:
            raw = await asyncio.wait_for(self.compile_rule_raw(text, deadline, feedback), remaining)
        rule = normalize(raw)
        rule["_source"] = source
        return rule

    fallback_first = os.environ.get("NW_FALLBACK_FIRST", "0") == "1"

    # Off by default: rule decisions come from the LLMs (Groq, local Qwen). NW_FALLBACK=1
    # enables the deterministic parser as a last resort when no LLM answer passes.
    use_fallback = os.environ.get("NW_FALLBACK", "1") == "1"

    def _fallback(self, text: str) -> tuple[dict, prober.ProbeReport] | None:
        """Deterministic parser for standard desk phrasings; None if it doesn't recognise the text.
        Last resort only: used when no LLM answer passes the checks (NW_FALLBACK=0 disables it)."""
        if not self.verify or not self.use_fallback:
            return None
        try:
            from .fallback import translate
            rule = normalize(translate(text))
        except Exception:
            try:  # general grammar compiler (connective recursive descent + keyword linking)
                from .grammar import compile_rule as _g
                g = _g({"id": "x", "text": text})
                rule = normalize({"when": g["when"], "then": g["then"], "stop": g["stop"]})
            except Exception:
                return None
        fixed, report, problems = self._check(text, rule, confirm_undefined=False)
        fixed["_source"] = "deterministic"
        return (fixed, report) if report.ok and not problems.get("unknown") else None

    async def _compile_verified(self, text: str, deadline: float) -> tuple[dict, bool]:
        if self.fallback_first:
            fb = self._fallback(text)
            if fb is not None:
                return self._finish(text, fb)
        best = await self._compile_llm(text, deadline)
        if best is None or not best[1].ok:
            fb = self._fallback(text)
            if fb is not None:
                log.warning("using deterministic fallback translation")
                best = fb
        if best is None:
            raise CompileFailed(text[:80])
        return self._finish(text, best)

    def _finish(self, text: str, best: tuple[dict, prober.ProbeReport]) -> tuple[dict, bool]:
        source = best[0].pop("_source", "groq")
        if not self.verify:
            source = "recorded"  # test-only translations, never an LLM
        self.sources[source] = self.sources.get(source, 0) + 1
        self.source_of[text] = source
        self.report_of[text] = best[1].as_dict()
        _undefine_unknown(best[0]["when"])  # names that stay unknown read a missing fact
        if not best[1].ok:
            log.warning("translation kept despite failed checks: %s", json.dumps(best[1].failures)[:300])
        if self.on_compiled:
            try:
                self.on_compiled(text, best[0], dict(best[1].as_dict(), source=source))
            except Exception:  # auditing must never break compilation
                log.exception("audit hook failed")
        return best[0], best[1].ok

    async def _compile_llm(self, text: str, deadline: float) -> tuple[dict, prober.ProbeReport] | None:
        """Round 1: N translations in parallel; the first that passes every check wins.
        Agreeing UNDEFINED answers confirm each other. Round 2 (if time remains): one
        re-ask carrying the exact failing checks of the best candidate."""
        best: tuple[dict, prober.ProbeReport] | None = None
        best_problems: dict = {}
        n = max(1, self.parallel if self.verify else 1)
        # One fast (low-reasoning) Groq call hedges against a slow medium one on complex rules.
        fast = n > 1 and getattr(self, "supports_effort", False)
        sources = ["groq"] * (n - 1) + (["groq-fast"] if fast else ["groq"] if n > 1 else [])
        sources = sources or ["groq"]
        if getattr(self, "qwen_translate", False) and self.verify:
            sources.append("qwen")
        tasks = [asyncio.create_task(self._one(text, deadline, None, src)) for src in sources]
        undefined_answers: list[dict] = []
        fast_ok = None
        try:
            for fut in asyncio.as_completed(tasks, timeout=max(0.1, deadline - time.monotonic() - 1.2)):
                try:
                    rule = await fut
                except Exception as exc:
                    log.warning("translation failed: %r", exc)
                    continue
                source = rule.pop("_source", "groq")
                try:
                    fixed, report, problems = self._check(text, rule, confirm_undefined=True)
                except Exception:  # a checking bug must never discard an LLM answer
                    log.exception("check failed; keeping the translation unverified")
                    fixed, report, problems = rule, prober.ProbeReport(ok=False), {}
                fixed["_source"] = source
                if report.ok and source != "groq-fast":
                    best = (fixed, report)
                    break
                if report.ok:  # fast answer passes: keep it, but wait briefly for a medium one
                    fast_ok = (fixed, report)
                    continue
                if problems.get("undefined") and not problems.get("unknown") and \
                        not [f for f in report.failures if "number" in f]:
                    undefined_answers.append(fixed)
                    if len(undefined_answers) >= 2 and all(
                            a == undefined_answers[0] for a in undefined_answers):
                        best = (fixed, prober.ProbeReport(ok=True))   # two agree: confirmed
                        break
                if best is None or len(report.failures) < len(best[1].failures):
                    best, best_problems = (fixed, report), problems
                elif best is not None and not best[1].ok and len(report.failures) == len(best[1].failures):
                    pass
        except asyncio.TimeoutError:
            pass  # medium answers still running near the deadline: use what passed
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
        if (best is None or not best[1].ok) and fast_ok is not None:
            best = fast_ok
        if best is not None and not best[1].ok and time.monotonic() < deadline - 1.0:
            try:
                rule = await self._one(text, deadline, self._feedback(text, best[1], best_problems))
                source = rule.pop("_source", "groq")
                fixed, report, _ = self._check(text, rule, confirm_undefined=False)
                fixed["_source"] = source + "+reask"
                if report.ok or len(report.failures) < len(best[1].failures):
                    best = (fixed, report)
            except Exception as exc:
                log.warning("re-ask failed: %r", exc)
        elif best is None and time.monotonic() < deadline - 1.0:
            try:
                rule = await self._one(text, deadline, None)
                source = rule.pop("_source", "groq")
                fixed, report, _ = self._check(text, rule, confirm_undefined=False)
                fixed["_source"] = source
                best = (fixed, report)
            except Exception as exc:
                log.warning("last translation attempt failed: %r", exc)
        return best

    async def compile_ruleset(self, ruleset: dict, deadline: float) -> list[dict]:
        enabled = [r for r in ruleset["rules"] if r.get("enabled")]
        results = await asyncio.gather(
            *(self.compile_text(r["text"], deadline) for r in enabled), return_exceptions=True)
        compiled = []
        for meta, res in zip(enabled, results):
            if isinstance(res, BaseException):
                log.error("rule %s left out: %r", meta["id"], res)
                continue
            compiled.append({"id": meta["id"], "priority": meta["priority"], "enabled": True,
                             "when": res["when"], "then": res["then"], "stop": res["stop"],
                             "text": meta["text"], "source": self.source_of.get(meta["text"], "?")})
        if enabled and not compiled:
            raise CompileFailed("no enabled rule compiled")
        return compiled


class StaticCompiler(Compiler):
    """Recorded translations keyed by exact text (tests, replays, CI). Trusted as-is."""

    verify = False

    def __init__(self, mapping: dict[str, dict], **kw):
        super().__init__(**kw)
        self.mapping = mapping

    async def compile_rule_raw(self, text, deadline, feedback=None):
        if text not in self.mapping:
            raise KeyError("no recorded translation")
        return self.mapping[text]


# ---------------------------------------------------------------- validation
def _cond_ok(c, depth=0) -> None:
    if depth > 8 or not isinstance(c, dict):
        raise ValueError("bad condition node")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise ValueError(f"{k} must be a list")
        for x in c[k]:
            _cond_ok(x, depth + 1)
    elif "not" in c:
        _cond_ok(c["not"], depth + 1)
    else:
        if c.get("op") not in OPERATORS:
            raise ValueError(f"unknown operator {c.get('op')!r}")
        if not isinstance(c.get("fact"), str):
            raise ValueError("leaf without fact")


def _simplify(c):
    """Drop schema-padding keys so the condition matches Rule Language §1.1 exactly."""
    if "all" in c and isinstance(c["all"], list):
        return {"all": [_simplify(x) for x in c["all"]]}
    if "any" in c and isinstance(c["any"], list):
        return {"any": [_simplify(x) for x in c["any"]]}
    if "not" in c:
        return {"not": _simplify(c["not"])}
    if c.get("kind") in ("all", "any"):
        return {c["kind"]: [_simplify(x) for x in c.get("children", [])]}
    if c.get("kind") == "not":
        return {"not": _simplify(c["children"][0])}
    return {"fact": c["fact"], "op": c["op"], "value": c.get("value")}


KNOWN_FACTS = set(ALL_FACTS) | {UNDEFINED}
_EVENT_SET = set(EVENT_FIELDS)


def resolve_keyword(name: str) -> str | None:
    """Map an unambiguous near-miss onto its keyword (e.g. a built-in written with "f.",
    an event field without "event."); None when there is no single match."""
    if name in KNOWN_FACTS:
        return name
    bare = name[2:] if name.startswith("f.") else name[6:] if name.startswith("event.") else name
    candidates = {c for c in (f"counterparty.{bare}", f"txn.{bare}", f"account.{bare}", bare,
                              f"event.{bare}", f"f.{bare}") if c in KNOWN_FACTS}
    candidates |= {b for b in BUILTINS if b.split(".", 1)[1] == bare}
    return candidates.pop() if len(candidates) == 1 else None


def _resolve_facts(c) -> list[str]:
    """Rewrite near-miss keywords in place; return the names that stay unknown."""
    unknown: list[str] = []
    if isinstance(c, dict):
        if "fact" in c and isinstance(c["fact"], str):
            fixed = resolve_keyword(c["fact"])
            if fixed is None:
                unknown.append(c["fact"])
            else:
                c["fact"] = fixed
        for k in ("all", "any"):
            for x in c.get(k, []) if isinstance(c.get(k), list) else []:
                unknown += _resolve_facts(x)
        if "not" in c:
            unknown += _resolve_facts(c["not"])
    return unknown


def unknown_facts(rule: dict) -> list[str]:
    # A feature-shaped name for a window the table lacks is a legitimate undefined fact.
    return [f for f in _all_facts(rule["when"]) if f not in KNOWN_FACTS and not is_feature_shaped(f)]


def _all_facts(c) -> list[str]:
    out: list[str] = []
    if isinstance(c, dict):
        if "fact" in c:
            out.append(c["fact"])
        for k in ("all", "any"):
            for x in c.get(k, []) if isinstance(c.get(k), list) else []:
                out += _all_facts(x)
        if "not" in c:
            out += _all_facts(c["not"])
    return out


_WINDOW = re.compile(r"(\d+)\s+minutes?\s+before", re.I)


def _undefine_unknown(c) -> None:
    if isinstance(c, dict):
        if "fact" in c and c["fact"] not in KNOWN_FACTS and not is_feature_shaped(c["fact"]):
            c["fact"] = UNDEFINED
        for k in ("all", "any"):
            for x in c.get(k, []) if isinstance(c.get(k), list) else []:
                _undefine_unknown(x)
        if "not" in c:
            _undefine_unknown(c["not"])


def window_hints(text: str) -> str:
    """Features whose window matches an "N minutes before" phrase of the text."""
    wins = {int(m) for m in _WINDOW.findall(text)}
    names = [n for n, f in sorted(FEATURES.items()) if f.window in wins]
    return ", ".join(names)


def normalize(raw: dict) -> dict:
    """Accept {"when","decision",...} or {"when","then",...}; return the compiled form."""
    if not isinstance(raw, dict) or "when" not in raw:
        raise ValueError("missing 'when'")
    when = _simplify(raw["when"])
    _cond_ok(when)
    _resolve_facts(when)
    then = raw.get("then") if isinstance(raw.get("then"), dict) else raw
    decision, reason = then.get("decision"), then.get("reason") or "NONE"
    if decision not in DECISIONS:
        raise ValueError(f"bad decision {decision!r}")
    if reason not in REASONS:
        raise ValueError(f"bad reason {reason!r}")
    freeze = bool(then.get("freeze")) and decision == "DECLINE"
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze},
            "stop": bool(raw.get("stop"))}


# ------------------------------------------------------------------- prompt
def _feature_line(name: str) -> str:
    f = FEATURES[name]
    key = {"account_id": "same account", "customer.id": "same customer", "card_id": "same card",
           "device_id": "same device", "counterparty.account_id": "same payee account"}[f.key]
    what = {"count": "number of", "distinct": f"number of different {f.target} among",
            "sum": "sum of amount over", "max": "largest amount among", "last": f"{f.target} of the latest",
            "mins_since": "whole minutes since the latest"}[f.agg]
    window = f" in the {f.window} minutes before" if f.window else ""
    cur = " (current event also counts)" if f.include_current else ""
    filt = {"f.dev_big_60m": " with amount at least 10000", "f.small_card_10m": " with amount at most 100",
            "f.out_new_sum_90m": " to payees never paid before (first_seen null)"}.get(name, "")
    if name in ("f.dev_fail_30m", "f.failed_25m", "f.mins_since_fail") or name.startswith("f.failed_logins_"):
        filt = " that FAILED (success false)"
    if name == "f.mins_since_login":
        filt = " that SUCCEEDED"
    return f"{name}: {what} earlier {'/'.join(f.types)}{filt} of the {key}{window}{cur}"


BUILTIN_MEANINGS = {
    "account.balance": "available balance just before this event",
    "txn.hour": "Dhaka clock hour 0-23 of the event",
    "txn.geo_is_home": "boolean: geo equals customer's home_geo",
    "txn.amount_pct_of_monthly_avg": "floor(amount*100/max(1,avg_monthly_out))",
    "counterparty.is_new": "boolean: transfer to a payee this customer never paid before",
    "counterparty.first_seen_days": "days since the customer first paid this payee",
    "counterparty.confirmed_fraud": "boolean: analysts confirmed this payee as a fraudster",
    "counterparty.mins_since_beneficiary_add": "minutes since this customer added this payee as a beneficiary",
}

SYSTEM_PROMPT = f"""You translate one bank fraud rule, spoken in English by a risk desk, into an exact JSON rule.

OUTPUT: {{"when": condition, "decision": "APPROVE|HOLD|DECLINE", "reason": one of {list(REASONS)}, "freeze": bool, "stop": bool}}
condition := {{"fact": KEYWORD, "op": OP, "value": V}} | {{"all": [condition,...]}} | {{"any": [condition,...]}} | {{"not": condition}}
OP: eq, neq (same JSON type), gt, gte, lt, lte (integers), in, not_in (array), contains_any (array of strings, case-insensitive substring), is_missing (value null).

CONVENTIONS (always followed by the desk):
- "X or more"/"at least X" -> gte X. "X or less"/"no more than X" -> lte X. "more than X" -> gt X. "less than X" -> lt X.
- "is not equal to"/"is something other than" -> neq. "it is not the case that ..." -> not over that whole group. "is missing or null" -> is_missing.
- NEVER simplify negations: "it is not the case that X is not equal to V" is {{"not": {{"fact": X, "op": "neq", "value": V}}}}, not eq. A missing fact makes every leaf false (also neq and not_in), so not(neq) and eq differ when the fact is missing.
- "is one of" -> in, "is none of" -> not_in (keep every element, in order). "contains any of these, ignoring case" -> contains_any.
- Quoted text values are copied exactly (case, spaces, Bangla). Numbers exactly as written. Booleans true/false. "the number 1" -> 1, "the string \\"7000\\"" -> "7000" (keep the stated type even if odd).
- Plain-word enum values map to exact codes: rails NPSB, BEFTN, RTGS, INTERNAL; segments STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL; age bands 18-25, 26-35, 36-45, 46-59, 60+; entry modes ONLINE, POS; verdicts FRAUD, LEGIT; event types as listed below.
- Grouping is explicit ("both ... and", "either ... or", "all of these", "any one of these", "three things: ..."). Nest exactly as said.
- "it's a transfer to a payee they have never paid before" is ONLY counterparty.is_new eq true (do not add an event.type check unless a separate condition about the kind of event is stated).
- Outgoing payments are always said with their four kinds (transfers, MFS cash-outs, card payments, bill payments).
- Outcome words: "approve it"/"hold it"/"decline it"; reasons "as an account takeover"=ACCOUNT_TAKEOVER, "as mule activity"=MULE_ACTIVITY, "as a social engineering scam"=SOCIAL_ENGINEERING_SCAM, "as card testing"=CARD_TESTING, "as a dormant reactivation"=DORMANT_REACTIVATION, "with no fraud reason"=NONE; "freeze the account" -> freeze true; "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Use ONLY keywords listed below. If the text names a listed feature but with a window the table does not have (e.g. failed logins "in the 35 minutes before"), write the feature name with that window, e.g. "f.failed_logins_35m" (it reads as missing). For any other undefined concept (a risk score, anything not in the table) use fact "{UNDEFINED}". Keep the operator and value as said. Never approximate with a different window.
- Every part of the condition is said; add nothing else.

EVENT FIELD KEYWORDS (current event): {", ".join(EVENT_FIELDS)}
Event types: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT (MFS cash-out), CARD_TXN (card payment), BILL_PAY (bill payment), SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT.

BUILT-IN FACTS:
{chr(10).join(f"{k}: {v}" for k, v in BUILTIN_MEANINGS.items())}

FEATURES (history of tonight; "in the N minutes before this event", both ends included):
{chr(10).join(_feature_line(n) for n in sorted(FEATURES))}

EXAMPLE
Text: "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
Answer: {{"when": {{"all": [{{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}, {{"fact": "counterparty.is_new", "op": "eq", "value": true}}, {{"any": [{{"fact": "event.amount", "op": "gte", "value": 50000}}, {{"fact": "f.out_count_10m", "op": "gte", "value": 1}}]}}]}}, "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true, "stop": true}}
Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Answer: {{"when": {{"all": [{{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}}, {{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}]}}, "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false, "stop": false}}

Answer with the JSON object only."""


def _schema() -> dict:
    scalar = [{"type": "string"}, {"type": "integer"}, {"type": "boolean"}, {"type": "null"}]
    leaf = {"type": "object", "additionalProperties": False, "required": ["fact", "op", "value"],
            "properties": {"fact": {"type": "string", "enum": list(ALL_FACTS) + [UNDEFINED]},
                           "op": {"type": "string", "enum": list(OPERATORS)},
                           "value": {"anyOf": scalar + [{"type": "array", "items": {"anyOf": scalar[:3]}}]}}}
    defs: dict = {"leaf": leaf}
    depth = 6
    for d in range(depth, -1, -1):
        options = [{"$ref": "#/$defs/leaf"}]
        if d < depth:
            child = {"$ref": f"#/$defs/n{d + 1}"}
            for k in ("all", "any"):
                options.append({"type": "object", "additionalProperties": False, "required": [k],
                                "properties": {k: {"type": "array", "items": child}}})
            options.append({"type": "object", "additionalProperties": False, "required": ["not"],
                            "properties": {"not": child}})
        defs[f"n{d}"] = {"anyOf": options}
    return {"type": "object", "additionalProperties": False,
            "required": ["when", "decision", "reason", "freeze", "stop"],
            "properties": {"when": {"$ref": "#/$defs/n0"},
                           "decision": {"type": "string", "enum": list(DECISIONS)},
                           "reason": {"type": "string", "enum": list(REASONS)},
                           "freeze": {"type": "boolean"}, "stop": {"type": "boolean"}},
            "$defs": defs}


def _qwen_post(url: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


class GroqCompiler(Compiler):
    URL = "https://api.groq.com/openai/v1/chat/completions"
    supports_effort = True

    def __init__(self, api_key: str, model: str | None = None, **kw):
        super().__init__(**kw)
        self.api_key = api_key
        self.model = model or os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
        self.reasoning = os.environ.get("GROQ_REASONING_EFFORT", "medium")
        # Strict json_schema mode is off by default: measured live, Groq's validator
        # rejected a correct nested answer, and the schema costs ~1.4K tokens per call.
        # json_object mode + local validation + the prober is the production path.
        self.use_schema = os.environ.get("GROQ_STRICT_SCHEMA", "0") == "1"
        # Local Qwen (Ollama) translates in parallel with Groq when OLLAMA_BASE_URL is set.
        self.ollama = (os.environ.get("OLLAMA_BASE_URL") or "").rstrip("/")
        self.qwen_model = os.environ.get("QWEN_MODEL", "qwen3:0.6b")
        self.qwen_translate = bool(self.ollama) and os.environ.get("NW_QWEN_TRANSLATE", "1") == "1"
        # Groq counts max_completion_tokens against tokens-per-minute, so keep it tight.
        self.max_tokens = int(os.environ.get("GROQ_MAX_TOKENS", "3000"))

    def _post(self, body: dict, timeout: float) -> dict:
        req = urllib.request.Request(
            self.URL, data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
                     "User-Agent": "night-watch/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())

    async def compile_rule_raw(self, text, deadline, feedback=None, effort=None):
        if not self.api_key:
            raise RuntimeError("no GROQ_API_KEY")  # the deterministic fallback takes over
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}"}]
        if feedback:
            messages.append({"role": "user", "content": feedback})
        body = {"model": self.model, "messages": messages, "temperature": 0,
                "max_completion_tokens": self.max_tokens}
        if self.model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = effort or self.reasoning
        if self.use_schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "compiled_rule", "strict": True, "schema": _schema()}}
        else:
            body["response_format"] = {"type": "json_object"}
        loop = asyncio.get_running_loop()
        lowered = False
        while True:
            timeout = max(0.5, deadline - time.monotonic() - 0.2)
            try:
                data = await loop.run_in_executor(_GROQ_POOL, self._post, body, timeout)
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[:500]
                if exc.code == 429:
                    wait = _retry_after(exc, detail)
                    if time.monotonic() + wait + 1.0 < deadline:
                        log.warning("groq rate limited; retrying in %.2fs", wait)
                        await asyncio.sleep(wait)
                        continue
                low = detail.lower()
                if (exc.code == 400 and "json_validate" in low and not self.use_schema and not lowered
                        and body.get("reasoning_effort") not in (None, "low")
                        and time.monotonic() + 1.5 < deadline):
                    # Observed live: long deliberation ends with an empty generation.
                    # Retry at once with short reasoning, which answers in about a second.
                    log.warning("empty/invalid generation; retrying with reasoning_effort=low")
                    body = dict(body, reasoning_effort="low")
                    lowered = True
                    continue
                if self.use_schema and exc.code == 400 and any(
                        k in low for k in ("schema", "json_validate", "response_format")):
                    # Strict mode rejected (schema support or json_validate_failed): the
                    # re-ask uses json_object mode; local validation still applies.
                    log.warning("strict schema request failed, falling back to json_object: %s", detail)
                    self.use_schema = False
                raise RuntimeError(f"groq HTTP {exc.code}: {detail}") from None
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)


_TRY_AGAIN = re.compile(r"try again in ([0-9.]+)(ms|s)", re.I)


def _retry_after(exc: urllib.error.HTTPError, detail: str) -> float:
    """Seconds to wait after a 429, from Retry-After or Groq's message; capped."""
    header = exc.headers.get("retry-after") if exc.headers else None
    try:
        if header:
            return min(5.0, max(0.1, float(header)))
    except ValueError:
        pass
    m = _TRY_AGAIN.search(detail)
    if m:
        val = float(m.group(1)) / (1000.0 if m.group(2).lower() == "ms" else 1.0)
        return min(5.0, max(0.1, val + 0.05))
    return 1.0


async def qwen_translate(compiler: "GroqCompiler", text: str, deadline: float) -> dict:
    """One translation by the local Qwen model through Ollama (same prompt as Groq)."""
    body = {"model": compiler.qwen_model, "stream": False, "format": "json", "think": False,
            "keep_alive": "24h", "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 600},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}"}]}
    timeout = max(0.5, deadline - time.monotonic() - 0.1)
    loop = asyncio.get_running_loop()
    if _QWEN_BUSY["n"] >= 2:
        raise RuntimeError("local Qwen busy; skipped for this rule")  # never queue behind it
    _QWEN_BUSY["n"] += 1
    try:
        data = await loop.run_in_executor(_QWEN_POOL, _qwen_post, compiler.ollama + "/api/chat", body, timeout)
    finally:
        _QWEN_BUSY["n"] -= 1
    return json.loads(data["message"]["content"])


def from_env(on_compiled=None) -> Compiler:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    recorded_path = os.environ.get("NW_RECORDED_RULES")
    if not key and recorded_path:
        with open(recorded_path, encoding="utf-8") as fh:
            return StaticCompiler(json.load(fh), on_compiled=on_compiled)
    if not key:
        log.warning("GROQ_API_KEY is not set: rules are translated by local Qwen only (if configured)")
    comp = GroqCompiler(key, on_compiled=on_compiled)
    if recorded_path and os.path.exists(recorded_path):
        with open(recorded_path, encoding="utf-8") as fh:
            for text, rule in json.load(fh).items():
                comp.cache[text] = normalize(rule)
    return comp
