"""Exact evaluation of the compiled rule language (Rule Language §1.3-1.4)."""
from __future__ import annotations

import unicodedata
from typing import Callable


class _Missing:
    __slots__ = ()

    def __repr__(self) -> str:
        return "MISSING"


MISSING = _Missing()


def jtype(v: object) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if v is None:
        return "null"
    if isinstance(v, list):
        return "array"
    return "object"


def _same(a: object, b: object) -> bool:
    return jtype(a) == jtype(b) and a == b


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact: object, op: str, value: object) -> bool:
    if op == "is_missing":
        return fact is MISSING or fact is None
    if fact is MISSING or fact is None:
        return False  # every other operator, including neq and not_in
    if op in ("eq", "neq"):
        if jtype(fact) != jtype(value) or jtype(fact) in ("array", "object"):
            return False
        return (fact == value) if op == "eq" else (fact != value)
    if op in ("gt", "gte", "lt", "lte"):
        if jtype(fact) != "number" or jtype(value) != "number":
            return False
        return {"gt": fact > value, "gte": fact >= value,
                "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_same(fact, el) for el in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        f = _norm(fact)
        return any(isinstance(el, str) and _norm(el) in f for el in value)
    return False  # unknown operator


def eval_cond(cond: object, get: Callable[[str], object]) -> bool:
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        kids = cond["all"]
        return isinstance(kids, list) and all(eval_cond(c, get) for c in kids)
    if "any" in cond:
        kids = cond["any"]
        return isinstance(kids, list) and any(eval_cond(c, get) for c in kids)
    if "not" in cond:
        return not eval_cond(cond["not"], get)
    if "fact" in cond and "op" in cond:
        return eval_leaf(get(cond["fact"]), cond["op"], cond.get("value"))
    return False


def facts_read(cond: object, out: list[str] | None = None) -> list[str]:
    """Fact names a condition reads, in first-appearance order."""
    out = [] if out is None else out
    if isinstance(cond, dict):
        if "fact" in cond:
            if cond["fact"] not in out:
                out.append(cond["fact"])
        for k in ("all", "any"):
            if isinstance(cond.get(k), list):
                for c in cond[k]:
                    facts_read(c, out)
        if "not" in cond:
            facts_read(cond["not"], out)
    return out


def ordered(rules: list[dict]) -> list[dict]:
    return sorted((r for r in rules if r.get("enabled")), key=lambda r: (r["priority"], r["id"]))


def select_rules(compiled_rules: list[dict], get) -> list[dict]:
    matched = []
    for r in ordered(compiled_rules):
        if eval_cond(r.get("when"), get):
            matched.append(r)
            if r.get("stop"):
                break
    return matched


SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def combine(matched: list[dict], default: dict) -> tuple[str, list[str]]:
    """Decision and reason codes from the matched rules.

    ASSUMPTION (the documents do not define conflicting matches; asked organizers):
    the most severe decision wins (DECLINE > HOLD > APPROVE), which is what
    Problem Statement §10.2 step 6 ("any matched DECLINE rule") implies; reason
    codes are those of all matched rules in evaluation order, de-duplicated,
    with NONE dropped unless nothing else is left.
    """
    if not matched:
        return default["decision"], [default.get("reason") or "NONE"]
    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
    reasons: list[str] = []
    for r in matched:
        code = r["then"].get("reason") or "NONE"
        if code != "NONE" and code not in reasons:
            reasons.append(code)
    return decision, reasons or ["NONE"]
