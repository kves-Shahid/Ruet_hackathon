"""The keyword table of Rule Language §2 as data.

Every feature is one ``Feature`` row: which event types count, the grouping key
shared with the current event, an optional filter, the window, the aggregation,
whether the current event counts, and the value when nothing counts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_TYPES = OUT_TYPES + IN_TYPES

EVENT_TYPES = (
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
)


def _failed(e: dict) -> bool:
    return e.get("success") is False


def _amount_at_least(n: int) -> Callable[[dict], bool]:
    def f(e: dict) -> bool:
        a = e.get("amount")
        return isinstance(a, int) and not isinstance(a, bool) and a >= n
    return f


def _amount_at_most(n: int) -> Callable[[dict], bool]:
    def f(e: dict) -> bool:
        a = e.get("amount")
        return isinstance(a, int) and not isinstance(a, bool) and a <= n
    return f


def _payee_new(e: dict) -> bool:
    cp = e.get("counterparty")
    return isinstance(cp, dict) and cp.get("first_seen") is None


@dataclass(frozen=True)
class Feature:
    types: tuple[str, ...]
    key: str                      # dotted path shared with the current event
    agg: str                      # count | distinct | sum | max | last | mins_since
    window: int | None = None     # minutes; None = whole night
    include_current: bool = False
    filter: Callable[[dict], bool] | None = field(default=None, compare=False)
    target: str | None = None     # field aggregated (distinct/sum/max/last)

    @property
    def empty(self):
        # count / distinct / sum are 0 when nothing counts; the rest are missing.
        return 0 if self.agg in ("count", "distinct", "sum") else None


ACC, CUST, CARD, DEV, PAYEE = "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id"

FEATURES: dict[str, Feature] = {
    "f.agents_90m": Feature(("MFS_CASHOUT",), ACC, "distinct", 90, True, target="agent_id"),
    "f.bills_20m": Feature(("BILL_PAY",), ACC, "count", 20),
    "f.card_30m": Feature(("CARD_TXN",), CARD, "count", 30),
    "f.card_cnt_5m": Feature(("CARD_TXN",), CARD, "count", 5),
    "f.card_count_10m": Feature(("CARD_TXN",), CARD, "count", 10),
    "f.card_max_120m": Feature(("CARD_TXN",), CARD, "max", 120, True, target="amount"),
    "f.card_max_30m": Feature(("CARD_TXN",), CARD, "max", 30, target="amount"),
    "f.card_txn_15m": Feature(("CARD_TXN",), CARD, "count", 15),
    "f.cash_count_60m": Feature(("MFS_CASHOUT",), CUST, "count", 60),
    "f.cash_max_45m": Feature(("MFS_CASHOUT",), ACC, "max", 45, target="amount"),
    "f.cashouts_10m": Feature(("MFS_CASHOUT",), ACC, "count", 10),
    "f.cp_senders_30m": Feature(("TRANSFER",), PAYEE, "distinct", 30, True, target="account_id"),
    "f.cust_amt_60m": Feature(("TRANSFER", "LOGIN"), CUST, "sum", 60, target="amount"),
    "f.dev_big_60m": Feature(("TRANSFER", "MFS_CASHOUT"), DEV, "count", 60, filter=_amount_at_least(10000)),
    "f.dev_fail_30m": Feature(("LOGIN",), DEV, "count", 30, filter=_failed),
    "f.dev_people_60m": Feature(("LOGIN", "TRANSFER"), DEV, "distinct", 60, target="customer.id"),
    "f.devices_60m": Feature(("LOGIN",), CUST, "distinct", 60, target="device_id"),
    "f.failed_25m": Feature(("LOGIN",), CUST, "count", 25, filter=_failed),
    "f.last_memo": Feature(("TRANSFER",), ACC, "last", target="memo"),
    "f.last_out_memo": Feature(("TRANSFER", "MFS_CASHOUT"), ACC, "last", target="memo"),
    "f.last_reset_method": Feature(("PASSWORD_RESET",), CUST, "last", target="method"),
    "f.mins_since_device_change": Feature(("DEVICE_CHANGE",), CUST, "mins_since"),
    "f.mins_since_fail": Feature(("LOGIN",), CUST, "mins_since", filter=_failed),
    "f.mins_since_login": Feature(("LOGIN",), CUST, "mins_since", filter=lambda e: e.get("success") is True),
    "f.mins_since_out": Feature(OUT_TYPES, ACC, "mins_since"),
    "f.mins_since_reset": Feature(("PASSWORD_RESET",), CUST, "mins_since"),
    "f.mins_since_sim_swap": Feature(("SIM_SWAP",), CUST, "mins_since"),
    "f.new_device": Feature(("DEVICE_CHANGE",), CUST, "last", target="new_device_id"),
    "f.out_cnt_60m": Feature(OUT_TYPES, ACC, "count", 60),
    "f.out_new_sum_90m": Feature(("TRANSFER",), ACC, "sum", 90, filter=_payee_new, target="amount"),
    "f.out_sum_30m_inc": Feature(OUT_TYPES, ACC, "sum", 30, True, target="amount"),
    "f.payers_60m": Feature(("TRANSFER",), PAYEE, "distinct", 60, target="account_id"),
    "f.senders_15m": Feature(("TRANSFER",), PAYEE, "distinct", 15, True, target="account_id"),
    "f.senders_to_cp_60m": Feature(("TRANSFER",), PAYEE, "distinct", 60, True, target="account_id"),
    "f.small_card_10m": Feature(("CARD_TXN",), CARD, "count", 10, filter=_amount_at_most(100)),
    "f.tr_max_60m": Feature(("TRANSFER",), ACC, "max", 60, target="amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = Feature(("LOGIN",), CUST, "count", _n, filter=_failed)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = Feature(OUT_TYPES, ACC, "count", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = Feature(OUT_TYPES, ACC, "sum", _n, target="amount")

BUILTINS = (
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)

EVENT_FIELDS = (
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band",
    "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo", "event.geo",
    "event.device_id", "event.rail", "event.memo", "event.counterparty.account_id",
    "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id",
    "event.merchant.id", "event.merchant.category", "event.merchant.country",
    "event.entry_mode", "event.biller_category", "event.source",
    "event.source_country", "event.success", "event.old_device_id",
    "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq",
    "event.verdict",
)

UNDEFINED = "UNDEFINED"   # compiler's marker for a concept the table does not define
ALL_FACTS = tuple(EVENT_FIELDS) + BUILTINS + tuple(sorted(FEATURES))
OPERATORS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")
DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = (
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
)


import re as _re
_FEATURE_SHAPE = _re.compile(r"^f\.[a-z][a-z0-9_]*$")


def is_feature_shaped(name: str) -> bool:
    """f.<name> that is not in the table (e.g. a window the table does not define).
    It reads as missing and is echoed as null in facts."""
    return isinstance(name, str) and bool(_FEATURE_SHAPE.match(name)) and name not in FEATURES


def is_graded_fact(name: str) -> bool:
    """Facts echoed in responses: built-ins and features (never event.* fields)."""
    return name in FEATURES or name in BUILTINS
