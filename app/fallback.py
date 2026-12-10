"""Deterministic fallback translator for standard desk phrasings (no LLM).

Used only when the model gives no translation that passes every check (Groq down,
rate-limited past the deadline, or a translation the prober rejects). It knows the
leaf phrasings and the explicit groupings of Rule Language §1.7 ("both ... and ...",
"either ... or ...", "all of these: ...", "it is not the case that ..."). Anything it
does not recognise raises KeyError, so it never guesses.
"""
from __future__ import annotations

import re

from . import prober

N = r"(-?\d+)"
Q = r'"([^"]*)"'
OUT = r"outgoing payments \(transfers, MFS cash-outs, card payments or bill payments\)"


def L(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def _ints(s: str) -> list[int]:
    return [int(x) for x in re.findall(r"-?\d+", s)]


def _quoted(s: str) -> list[str]:
    return re.findall(r'"([^"]*)"', s)


AMOUNT_OPS = [(r"the amount is at least " + N + r" Taka", "gte"),
              (r"the amount is more than " + N + r" Taka", "gt"),
              (r"the amount is " + N + r" Taka or less", "lte"),
              (r"the amount is less than " + N + r" Taka", "lt"),
              (r"the amount equals " + N, "eq"),
              (r"the amount is not equal to " + N, "neq")]


def _split_top(s: str, sep: str) -> list[str] | None:
    """Split on a separator word outside quotes, at the top level only."""
    parts, depth, cur, i, inq = [], 0, "", 0, False
    while i < len(s):
        ch = s[i]
        if ch == '"':
            inq = not inq
        if not inq and s.startswith(sep, i):
            parts.append(cur)
            cur, i = "", i + len(sep)
            continue
        cur += ch
        i += 1
    parts.append(cur)
    return parts if len(parts) > 1 else None


def condition(c: str):
    c = c.strip()
    m = re.fullmatch(r"both the payee is new and either the amount is at least " + N
                     + r" Taka or the transaction location equals " + Q, c)
    if m:
        return {"all": [L("counterparty.is_new", "eq", True),
                        {"any": [L("event.amount", "gte", int(m[1])), L("event.geo", "eq", m[2])]}]}
    m = re.fullmatch(r"the total amount of " + OUT + r" from this account in the " + N
                     + r" minutes before this event, (excluding this payment|including this payment if it "
                       r"qualifies), is at least " + N + r" Taka", c)
    if m:
        w, inc, v = int(m[1]), m[2].startswith("including"), int(m[3])
        if inc:
            fact = "f.out_sum_30m_inc" if w == 30 else "UNDEFINED"
        else:
            fact = f"f.out_sum_{w}m" if w in (15, 30, 60, 90) else "UNDEFINED"
        return L(fact, "gte", v)
    for pat, op in AMOUNT_OPS:
        m = re.fullmatch(pat, c)
        if m:
            return L("event.amount", op, int(m[1]))
    m = re.fullmatch(r"the amount is (one|none) of these values: ([-\d, ]+)", c)
    if m:
        return L("event.amount", "in" if m[1] == "one" else "not_in", _ints(m[2]))
    m = re.fullmatch(r"the payment memo contains any of these, ignoring case: (.*)", c)
    if m:
        return L("event.memo", "contains_any", _quoted(m[1]))
    m = re.fullmatch(r"the payment memo is not equal to " + Q, c)
    if m:
        return L("event.memo", "neq", m[1])
    m = re.fullmatch(r"the payment memo is none of these: (.*)", c)
    if m:
        return L("event.memo", "not_in", _quoted(m[1]))
    if c == "the payment memo is missing or null":
        return L("event.memo", "is_missing", None)
    m = re.fullmatch(r"it is not the case that (.*)", c)
    if m:
        return {"not": condition(m[1])}
    m = re.fullmatch(r"the customer has failed to log in at least " + N + r" times? in the " + N
                     + r" minutes before this event", c)
    if m:
        w = int(m[2])
        return L(f"f.failed_logins_{w}m" if w in (20, 30, 45, 60) else "UNDEFINED", "gte", int(m[1]))
    m = re.fullmatch(r"whether the payee is new equals (?:the number " + N + r"|the string " + Q
                     + r"|(true|false))", c)
    if m:
        if m[1] is not None:
            v = int(m[1])
        elif m[2] is not None:
            v = m[2]
        else:
            v = m[3] == "true"
        return L("counterparty.is_new", "eq", v)
    if c == "all of an empty list of conditions are met, which is always true":
        return {"all": []}
    if c == "any of an empty list of conditions are met, which is never true":
        return {"any": []}
    if c == "the transfer rail is one of an empty list of values, which is never true":
        return L("event.rail", "in", [])
    if c == "the transfer rail is none of an empty list of values, which is always true":
        return L("event.rail", "not_in", [])
    m = re.fullmatch(r"the available account balance is at least " + N + r" Taka", c)
    if m:
        return L("account.balance", "gte", int(m[1]))
    m = re.fullmatch(r"the customer's latest SIM swap was " + N + r" minutes ago or less", c)
    if m:
        return L("f.mins_since_sim_swap", "lte", int(m[1]))
    m = re.fullmatch(r"the number of " + OUT + r" from this account in the " + N
                     + r" minutes before this one is at least " + N, c)
    if m:
        w = int(m[1])
        return L(f"f.out_count_{w}m" if w in (10, 15, 20, 25, 30) else "UNDEFINED", "gte", int(m[2]))
    if c == "the payee has been confirmed as a fraudster by the analysts":
        return L("counterparty.confirmed_fraud", "eq", True)
    if c in ("the payee is new", "it's a transfer to a payee they have never paid before",
             "it's a transfer to a payee this customer has never paid before"):
        return L("counterparty.is_new", "eq", True)
    # Explicit groupings of Rule Language §1.7.
    for word, sep, kind in (("both", " and ", "all"), ("either", " or ", "any")):
        m = re.fullmatch(word + r" (.+)", c)
        if not m:
            continue
        parts = _split_top(m[1], sep) or []
        for i in range(1, len(parts)):  # the first split where both halves are conditions
            try:
                return {kind: [condition(sep.join(parts[:i])), condition(sep.join(parts[i:]))]}
            except KeyError:
                continue
    m = re.fullmatch(r"(all|any one) of these: (.+)", c)
    if m:
        parts = [p.strip() for p in re.split(r";\s*", m[2]) if p.strip()]
        return {"all" if m[1] == "all" else "any": [condition(p) for p in parts]}
    raise KeyError(f"no template for condition: {c!r}")


def translate(text: str) -> dict:
    m = re.fullmatch(r"If (.*), then (.*)", text.strip())
    if not m:
        raise KeyError(f"unrecognised rule shape: {text!r}")
    out = prober.parse_outcome(text)
    if not {"decision", "reason", "stop"} <= set(out):
        raise KeyError("outcome words not recognised")
    return {"when": condition(m[1]),
            "then": {"decision": out["decision"], "reason": out["reason"], "freeze": out["freeze"]},
            "stop": out["stop"]}
