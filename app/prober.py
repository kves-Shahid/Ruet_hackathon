"""Deterministic checks of a compiled rule against the desk's wording conventions.

Rule Language §1.7 fixes how outcomes and boundaries are said, so two things can
be verified without any model:

* the outcome (decision, reason, freeze, stop) is read straight from the fixed
  outcome words;
* every boundary phrase ("50000 Taka or more", "more than 3", "at least 2",
  "60 minutes ago or less") must appear in the compiled rule as a leaf with that
  number and the matching operator. Each leaf is probed at N-1, N and N+1 so a
  `gt` written for "2 or more" fails at exactly 2.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .engine import eval_leaf

_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
_NUM = r"(-?\d+)"
_UNIT = r"(?:\s+(?:Taka|minutes?|times?|days?|percent|%))?"

# (regex, operator). Order matters: "no more than" before "more than".
_BOUNDARY = [
    (re.compile(r"\bno more than\s+" + _NUM, re.I), "lte"),
    (re.compile(r"\bno less than\s+" + _NUM, re.I), "gte"),
    (re.compile(r"\bat least\s+" + _NUM, re.I), "gte"),
    (re.compile(r"\bat most\s+" + _NUM, re.I), "lte"),
    (re.compile(_NUM + _UNIT + r"(?:\s+ago)?\s+or more\b", re.I), "gte"),
    (re.compile(_NUM + _UNIT + r"(?:\s+ago)?\s+or less\b", re.I), "lte"),
    (re.compile(r"\bmore than\s+" + _NUM, re.I), "gt"),
    (re.compile(r"\bless than\s+" + _NUM, re.I), "lt"),
    (re.compile(r"\bfewer than\s+" + _NUM, re.I), "lt"),
]

_REASONS = [
    (re.compile(r"\bas an? account takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bas mule activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bas an? social engineering scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bas card testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bas an? dormant reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bwith no fraud reason\b", re.I), "NONE"),
]
_DECISIONS = [
    (re.compile(r"\bdecline it\b", re.I), "DECLINE"),
    (re.compile(r"\bhold it\b", re.I), "HOLD"),
    (re.compile(r"\bapprove it\b", re.I), "APPROVE"),
]
_FREEZE = re.compile(r"\bfreeze the account\b", re.I)
_STOP = re.compile(r"\bdon[’']?t check any further rules\b|\bdo not check any further rules\b", re.I)
_CONT = re.compile(r"\bkeep checking the rest\b", re.I)


def strip_quotes(text: str) -> str:
    """Remove quoted open-text values so memo words can't look like outcome words."""
    return _QUOTED.sub('""', text)


def parse_outcome(text: str) -> dict:
    """Outcome fields that the fixed outcome words determine; absent when unsure."""
    t = strip_quotes(text)
    out: dict = {}
    dec = {d for rx, d in _DECISIONS if rx.search(t)}
    if len(dec) == 1:
        out["decision"] = dec.pop()
    rea = {r for rx, r in _REASONS if rx.search(t)}
    if len(rea) == 1:
        out["reason"] = rea.pop()
    out["freeze"] = bool(_FREEZE.search(t))
    stop, cont = bool(_STOP.search(t)), bool(_CONT.search(t))
    if stop != cont:
        out["stop"] = stop
    return out


# Boundary-looking phrases that are not thresholds: the "60+" age band, and the
# fixed filters built into two features (said when the desk names the feature).
_AGE_BAND = re.compile(r"\baged?\s+(?:of\s+)?$", re.I)
FEATURE_FILTERS = {"f.small_card_10m": ("lte", 100), "f.dev_big_60m": ("gte", 10000)}


def boundaries(text: str) -> list[tuple[str, int]]:
    """(operator, number) for each boundary phrase, in the order they occur."""
    t = strip_quotes(text)
    found: list[tuple[int, str, int]] = []
    taken: list[tuple[int, int]] = []
    for rx, op in _BOUNDARY:
        for m in rx.finditer(t):
            span = m.span()
            if op == "gte" and m.group(1) == "60" and _AGE_BAND.search(t[max(0, span[0] - 12):span[0]]):
                continue
            if any(not (span[1] <= a or span[0] >= b) for a, b in taken):
                continue
            taken.append(span)
            found.append((span[0], op, int(m.group(1))))
    return [(op, n) for _, op, n in sorted(found)]


def _leaves(cond, out=None):
    out = [] if out is None else out
    if isinstance(cond, dict):
        if "fact" in cond:
            out.append(cond)
        for k in ("all", "any"):
            for c in cond.get(k, []) if isinstance(cond.get(k), list) else []:
                _leaves(c, out)
        if "not" in cond:
            _leaves(cond["not"], out)
    return out


@dataclass
class ProbeReport:
    ok: bool
    checked: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    outcome_fixes: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "checked": self.checked, "failures": self.failures,
                "unchecked": self.unchecked, "outcome_fixes": self.outcome_fixes}


def _probe(op: str, n: int) -> dict[int, bool]:
    return {x: eval_leaf(x, op, n) for x in (n - 1, n, n + 1)}


def probe(text: str, compiled: dict) -> ProbeReport:
    """Check a compiled rule {"when","then","stop"} against its English text."""
    rep = ProbeReport(ok=True)
    leaves = _leaves(compiled.get("when"))
    numeric = [lf for lf in leaves
               if lf.get("op") in ("gt", "gte", "lt", "lte")
               and isinstance(lf.get("value"), int) and not isinstance(lf.get("value"), bool)]
    built_in = {FEATURE_FILTERS[lf["fact"]] for lf in leaves if lf.get("fact") in FEATURE_FILTERS}
    for want_op, n in boundaries(text):
        if (want_op, n) in built_in:
            continue
        cands = [lf for lf in numeric if lf["value"] == n]
        expect = _probe(want_op, n)
        if not cands:
            rep.ok = False
            rep.failures.append({"phrase_op": want_op, "number": n, "problem": "no comparison with this number"})
            continue
        good = [lf for lf in cands if _probe(lf["op"], n) == expect]
        entry = {"phrase_op": want_op, "number": n, "facts": [lf["fact"] for lf in cands],
                 "expected": {str(k): v for k, v in expect.items()}}
        if good:
            rep.checked.append(entry)
        else:
            rep.ok = False
            got = cands[0]
            entry.update(problem=f"compiled as {got['fact']} {got['op']} {n}",
                         got={str(k): v for k, v in _probe(got["op"], n).items()})
            rep.failures.append(entry)
    phrase_numbers = {n for _, n in boundaries(text)} | {n for _, n in built_in}
    for lf in numeric:
        if lf["value"] not in phrase_numbers:
            rep.unchecked.append(f"{lf['fact']} {lf['op']} {lf['value']}")
    neg = negation_failures(text, compiled) + typed_value_failures(text, compiled)
    if neg:
        rep.ok = False
        rep.failures.extend(neg)
    want = parse_outcome(text)
    then = compiled.get("then", {})
    for k in ("decision", "reason", "freeze"):
        if k in want and then.get(k, False if k == "freeze" else None) != want[k]:
            rep.outcome_fixes[k] = want[k]
    if "stop" in want and compiled.get("stop") != want["stop"]:
        rep.outcome_fixes["stop"] = want["stop"]
    return rep


_NOT_PHRASE = re.compile(r"\bit is not the case that\b", re.I)
_NEQ_PHRASE = re.compile(r"\bis not equal to\b|\bis something other than\b", re.I)


def _count(cond, pred) -> int:
    n = 0
    if isinstance(cond, dict):
        n += 1 if pred(cond) else 0
        for k in ("all", "any"):
            for c in cond.get(k, []) if isinstance(cond.get(k), list) else []:
                n += _count(c, pred)
        if "not" in cond:
            n += _count(cond["not"], pred)
    return n


def negation_failures(text: str, compiled: dict) -> list[dict]:
    """The desk says "it is not the case that" once per `not` and "is not equal to" /
    "is something other than" once per `neq` (Rule Language §1.7). A translation that
    simplifies a negation (e.g. not(neq) -> eq) changes the answer for missing facts."""
    t = strip_quotes(text)
    want_not, want_neq = len(_NOT_PHRASE.findall(t)), len(_NEQ_PHRASE.findall(t))
    when = compiled.get("when")
    got_not = _count(when, lambda c: "not" in c)
    got_neq = _count(when, lambda c: c.get("op") == "neq")
    out = []
    if got_not != want_not:
        out.append({"problem": f"negation: the text says 'it is not the case that' {want_not} time(s) but the "
                               f"rule has {got_not} 'not' node(s); keep each as a 'not' over the group it covers"})
    if got_neq != want_neq:
        out.append({"problem": f"negation: the text says 'is not equal to' {want_neq} time(s) but the rule has "
                               f"{got_neq} 'neq' leaf(s); never rewrite neq or simplify double negations"})
    return out


_TYPED_NUM = re.compile(r"\bthe number (-?\d+)\b", re.I)
_TYPED_STR = re.compile(r'\bthe string "([^"]*)"', re.I)


def _values(cond) -> list:
    out = []
    if isinstance(cond, dict):
        if "fact" in cond:
            v = cond.get("value")
            out.extend(v if isinstance(v, list) else [v])
        for k in ("all", "any"):
            for c in cond.get(k, []) if isinstance(cond.get(k), list) else []:
                out += _values(c)
        if "not" in cond:
            out += _values(cond["not"])
    return out


def typed_value_failures(text: str, compiled: dict) -> list[dict]:
    """ "the number 1" must appear as the integer 1 (never true); "the string "7000"" as a
    string (Rule Language §1.7, Types)."""
    vals = _values(compiled.get("when"))
    out = []
    for m in _TYPED_NUM.finditer(text):
        n = int(m.group(1))
        if not any(isinstance(v, int) and not isinstance(v, bool) and v == n for v in vals):
            out.append({"problem": f"typed value: the text says 'the number {n}', so the value must be the "
                                   f"integer {n} (not a boolean or string)"})
    for m in _TYPED_STR.finditer(text):
        if not any(isinstance(v, str) and v == m.group(1) for v in vals):
            out.append({"problem": f"typed value: the text says 'the string \"{m.group(1)}\"', so the value "
                                   f"must be that string"})
    return out


def repair(text: str, compiled: dict) -> tuple[dict, ProbeReport]:
    """Apply the fixes the conventions make unambiguous; returns (rule, report after)."""
    import copy
    fixed = copy.deepcopy(compiled)
    rep = probe(text, fixed)
    then = fixed.setdefault("then", {})
    for k, v in rep.outcome_fixes.items():
        if k == "stop":
            fixed["stop"] = v
        else:
            then[k] = v
    if then.get("decision") != "DECLINE":
        then["freeze"] = False
    ops_by_n: dict[int, set[str]] = {}
    for op, n in boundaries(text):
        ops_by_n.setdefault(n, set()).add(op)
    for failure in rep.failures:
        if "number" not in failure:  # negation / typed-value problems are re-asked, not auto-repaired
            continue
        n = failure["number"]
        if failure.get("problem", "").startswith("no comparison") or len(ops_by_n.get(n, ())) != 1:
            continue
        for lf in _leaves(fixed.get("when")):
            if lf.get("value") == n and lf.get("op") in ("gt", "gte", "lt", "lte"):
                lf["op"] = failure["phrase_op"]
    return fixed, probe(text, fixed)
