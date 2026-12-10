"""Request validation mapped to the exact contest errors (Problem Statement §7, §8.4).

Field checks only; session/account existence is checked by the session layer.
Raises ``Invalid(code)`` with MISSING_FIELD, INVALID_FIELD or UNKNOWN_TYPE.
"""
from __future__ import annotations

from .keywords import DECISIONS, EVENT_TYPES, REASONS
from .timeutil import parse_date, parse_ts


class Invalid(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _str(v) -> bool:
    return isinstance(v, str)


def _ts(v) -> bool:
    return parse_ts(v) is not None


def _pos_int(v) -> bool:
    return _int(v) and v > 0


def _nonneg_int(v) -> bool:
    return _int(v) and v >= 0


def _bool(v) -> bool:
    return isinstance(v, bool)


def _enum(values):
    return lambda v: isinstance(v, str) and v in values


def _require(obj: dict, name: str, check) -> None:
    if name not in obj or obj[name] is None:
        raise Invalid("MISSING_FIELD")
    if not check(obj[name]):
        raise Invalid("INVALID_FIELD")


def _obj(obj: dict, name: str, spec: dict) -> None:
    if name not in obj or obj[name] is None:
        raise Invalid("MISSING_FIELD")
    sub = obj[name]
    if not isinstance(sub, dict):
        raise Invalid("INVALID_FIELD")
    _fields(sub, spec)


def _fields(obj: dict, spec: dict) -> None:
    for name, check in spec.items():
        if isinstance(check, dict):
            _obj(obj, name, check)
        else:
            _require(obj, name, check)


CUSTOMER = {
    "id": _str, "segment": _enum(SEGMENTS), "age_band": _enum(AGE_BANDS),
    "account_age_days": _nonneg_int, "last_active_days": _nonneg_int,
    "avg_monthly_out": _nonneg_int, "home_geo": _str,
}
MERCHANT = {"id": _str, "category": _str, "country": _str}
BENEFICIARY = {"account_id": _str, "bank": _str, "name": _str}

TYPE_FIELDS: dict[str, dict] = {
    "ANALYST_VERDICT": {"ref_seq": _pos_int, "verdict": _enum(VERDICTS)},
    "BENEFICIARY_ADD": {"customer": CUSTOMER, "beneficiary": BENEFICIARY},
    "BILL_PAY": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "biller_category": _str},
    "CARD_TXN": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "card_id": _str,
                 "merchant": MERCHANT, "entry_mode": _enum(ENTRY_MODES)},
    "DEVICE_CHANGE": {"customer": CUSTOMER, "old_device_id": _str, "new_device_id": _str},
    "LOGIN": {"customer": CUSTOMER, "device_id": _str, "geo": _str, "success": _bool},
    "MFS_CASHOUT": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "agent_id": _str, "geo": _str},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": _str, "method": _str},
    "REMITTANCE_IN": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "source_country": _str},
    "RULES_UPDATE": {},
    "SALARY_CREDIT": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "source": _str},
    "SESSION_END": {},
    "SESSION_START": {},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "rail": _enum(RAILS),
                 "device_id": _str, "geo": _str},
}


def _memo(event: dict) -> None:
    if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
        raise Invalid("INVALID_FIELD")


def _counterparty(event: dict) -> None:
    if "counterparty" not in event or event["counterparty"] is None:
        raise Invalid("MISSING_FIELD")
    cp = event["counterparty"]
    if not isinstance(cp, dict):
        raise Invalid("INVALID_FIELD")
    _fields(cp, {"account_id": _str, "bank": _str, "name": _str})
    if "first_seen" not in cp:
        raise Invalid("MISSING_FIELD")  # the key is required, its value may be null
    if cp["first_seen"] is not None and parse_date(cp["first_seen"]) is None:
        raise Invalid("INVALID_FIELD")


def _ruleset(rs) -> None:
    if not isinstance(rs, dict):
        raise Invalid("INVALID_FIELD")
    _require(rs, "version", _str)
    _obj(rs, "default", {"decision": _enum(set(DECISIONS)), "reason": _enum(set(REASONS))})
    _require(rs, "rules", lambda v: isinstance(v, list))
    for rule in rs["rules"]:
        if not isinstance(rule, dict):
            raise Invalid("INVALID_FIELD")
        _fields(rule, {"id": _str, "priority": _int, "enabled": _bool, "text": _str})


def _config(cfg) -> None:
    if not isinstance(cfg, dict):
        raise Invalid("INVALID_FIELD")
    _fields(cfg, {"night_start": _ts, "night_end": _ts, "hold_capacity_per_hour": _nonneg_int,
                  "gap_timeout_ms": _nonneg_int})
    _require(cfg, "accounts", lambda v: isinstance(v, list))
    for acc in cfg["accounts"]:
        if not isinstance(acc, dict):
            raise Invalid("INVALID_FIELD")
        _fields(acc, {"account_id": _str, "customer_id": _str, "balance": _int})
    if "rules" not in cfg or cfg["rules"] is None:
        raise Invalid("MISSING_FIELD")
    _ruleset(cfg["rules"])


def validate(event: object) -> None:
    if not isinstance(event, dict):
        raise Invalid("MALFORMED_JSON")
    _fields(event, {"session_id": _str, "seq": _pos_int})
    if "type" not in event or event["type"] is None:
        raise Invalid("MISSING_FIELD")
    if not isinstance(event["type"], str):
        raise Invalid("INVALID_FIELD")
    if event["type"] not in EVENT_TYPES:
        raise Invalid("UNKNOWN_TYPE")
    _fields(event, {"ts": _ts, "received_at": _ts})
    etype = event["type"]
    _fields(event, TYPE_FIELDS[etype])
    if etype == "TRANSFER":
        _counterparty(event)
    if etype in ("TRANSFER", "MFS_CASHOUT"):
        _memo(event)
    if etype == "SESSION_START":
        if "config" not in event or event["config"] is None:
            raise Invalid("MISSING_FIELD")
        _config(event["config"])
    if etype == "RULES_UPDATE":
        if "rules" not in event or event["rules"] is None:
            raise Invalid("MISSING_FIELD")
        _ruleset(event["rules"])
