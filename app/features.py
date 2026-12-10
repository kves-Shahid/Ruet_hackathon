"""Feature computation over a night's history (Rule Language §1.6)."""
from __future__ import annotations

from .keywords import FEATURES, Feature
from .timeutil import epoch


def getpath(obj: object, path: str):
    """Dotted-path lookup; None when any step is absent or null."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def jkey(v: object) -> tuple[str, object]:
    """Identity that keeps JSON types apart (true != 1, "1" != 1)."""
    if isinstance(v, bool):
        return ("bool", v)
    if isinstance(v, (int, float)):
        return ("num", v)
    if isinstance(v, str):
        return ("str", v)
    return (type(v).__name__, repr(v))


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def compute_feature(name: str, history: list[dict], event: dict):
    feat = FEATURES.get(name)
    if feat is None:
        return None  # not in the keyword table: missing
    return _compute(feat, history, event)


def _compute(feat: Feature, history: list[dict], event: dict):
    key_val = getpath(event, feat.key)
    if key_val is None:
        return None  # current event has no value at the key: missing
    k = jkey(key_val)
    t = epoch(event["ts"])
    lo = t - feat.window * 60 if feat.window is not None else None

    def qualifies(e: dict) -> bool:
        if e.get("type") not in feat.types:
            return False
        ev = getpath(e, feat.key)
        if ev is None or jkey(ev) != k:
            return False
        if feat.filter is not None and not feat.filter(e):
            return False
        if lo is not None:
            et = epoch(e["ts"])
            if et < lo or et > t:
                return False
        return True

    pool = [e for e in history if qualifies(e)]
    if feat.include_current and qualifies(event):
        pool.append(event)

    if feat.agg == "count":
        return len(pool)
    if feat.agg == "distinct":
        seen = set()
        for e in pool:
            v = getpath(e, feat.target)
            if v is not None:
                seen.add(jkey(v))
        return len(seen)
    if feat.agg == "sum":
        return sum(e["amount"] for e in pool if _is_int(e.get("amount")))
    if feat.agg == "max":
        vals = [e["amount"] for e in pool if _is_int(e.get("amount"))]
        return max(vals) if vals else None
    if feat.agg == "last":
        if not pool:
            return None
        return getpath(pool[-1], feat.target)
    if feat.agg == "mins_since":
        if not pool:
            return None
        return (t - epoch(pool[-1]["ts"])) // 60
    raise ValueError(feat.agg)
