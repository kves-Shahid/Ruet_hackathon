"""End-to-end tests derived from Problem Statement §5-§10 and Rule Language §1.5-§1.6.

Compiled rules are supplied directly (keyed by rule text); no model is called."""
import copy
import json
from pathlib import Path

import pytest

from tests.helpers import run_night, run_waves

from ._build import (ALWAYS, NEVER, Rules, T, assert_ack, assert_body, assert_error,
                     beneficiary_add, bill, card, cashout, customer, device_change,
                     freeze, leaf, login, password_reset, remit, rules_update,
                     ruleset, salary, session_end, sim_swap, start, transfer, verdict)

S = "S-1"
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "night0.json"

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")


# ====================================================================== Night 0
def night0_compiled():
    d = json.loads(FIXTURE.read_text())
    texts = {}
    for dl in d["deliveries"]:
        ev = dl["event"]
        rs = ev.get("config", {}).get("rules") or ev.get("rules")
        if rs:
            for r in rs["rules"]:
                texts[r["id"], r["text"]] = None
    ato02 = {"when": {"all": [
        leaf("f.mins_since_sim_swap", "lte", 60),
        leaf("counterparty.is_new", "eq", True),
        {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True}
    ato03 = {"when": {"all": [leaf("f.failed_logins_45m", "gte", 2),
                              leaf("f.mins_since_sim_swap", "lte", 60)]},
             "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
             "stop": False}
    comp = {}
    for rid, text in texts:
        comp[text] = ato02 if rid == "R-ATO-02" else ato03
    return d, comp


def _check_expected(status, body, dl):
    assert status == dl["status"], (dl["event"]["seq"], status, body)
    exp = dl["body"]
    for k in GRADED:
        if k in exp:
            assert body.get(k) == exp[k], (dl["event"]["seq"], k, body)
    if exp["decision"] == "ACK":
        assert body.get("balance_after") is None
        assert body.get("facts") in (None, {})


def test_night0_sequential():
    d, comp = night0_compiled()
    out = run_night([dl["event"] for dl in d["deliveries"]], comp)
    assert len(out) == len(d["deliveries"])
    for (status, body), dl in zip(out, d["deliveries"]):
        _check_expected(status, body, dl)
    # seq 6 facts are exactly the four facts the live rules read (no event.amount)
    assert out[5][1]["facts"] == d["deliveries"][5]["body"]["facts"]
    assert isinstance(out[5][1].get("explanation"), str)


def test_night0_with_out_of_order_wave():
    d, comp = night0_compiled()
    by_seq = {dl["event"]["seq"]: dl for dl in d["deliveries"]}
    waves = [[by_seq[1]["event"]], [by_seq[2]["event"]],
             [by_seq[4]["event"], by_seq[3]["event"]],
             [by_seq[5]["event"]], [by_seq[6]["event"]], [by_seq[7]["event"]]]
    res = run_waves(waves, comp)
    sid = by_seq[1]["event"]["session_id"]
    for seq, dl in by_seq.items():
        (status, body), = res[(sid, seq)]
        _check_expected(status, body, dl)


# ====================================================================== validation
def base_transfer(seq=2, **kw):
    return transfer(S, seq, T(23, 0), 1000, **kw)


def _mut(fn):
    def f():
        ev = base_transfer()
        fn(ev)
        return ev
    return f


def _del(*path):
    def f(ev):
        cur = ev
        for p in path[:-1]:
            cur = cur[p]
        del cur[path[-1]]
    return f


def _set(value, *path):
    def f(ev):
        cur = ev
        for p in path[:-1]:
            cur = cur[p]
        cur[path[-1]] = value
    return f


INVALID_TRANSFERS = [
    ("MISSING_FIELD", _del("amount")),
    ("MISSING_FIELD", _set(None, "amount")),
    ("MISSING_FIELD", _del("account_id")),
    ("MISSING_FIELD", _set(None, "account_id")),
    ("MISSING_FIELD", _del("customer")),
    ("MISSING_FIELD", _set(None, "customer")),
    ("MISSING_FIELD", _del("counterparty")),
    ("MISSING_FIELD", _del("rail")),
    ("MISSING_FIELD", _set(None, "rail")),
    ("MISSING_FIELD", _del("device_id")),
    ("MISSING_FIELD", _del("geo")),
    ("MISSING_FIELD", _del("ts")),
    ("MISSING_FIELD", _del("received_at")),
    ("MISSING_FIELD", _del("type")),
    ("MISSING_FIELD", _set(None, "type")),
    ("MISSING_FIELD", _del("seq")),
    ("MISSING_FIELD", _del("session_id")),
    ("MISSING_FIELD", _del("counterparty", "first_seen")),
    ("MISSING_FIELD", _del("counterparty", "account_id")),
    ("INVALID_FIELD", _set(0, "amount")),
    ("INVALID_FIELD", _set(-5, "amount")),
    ("INVALID_FIELD", _set(1.5, "amount")),
    ("INVALID_FIELD", _set("100", "amount")),
    ("INVALID_FIELD", _set(True, "amount")),
    ("INVALID_FIELD", _set("SWIFT", "rail")),
    ("INVALID_FIELD", _set("npsb", "rail")),
    ("INVALID_FIELD", _set("2026-12-10 23:00:00", "ts")),
    ("INVALID_FIELD", _set("not a time", "ts")),
    ("INVALID_FIELD", _set("2026-13-40T99:00:00+06:00", "ts")),
    ("INVALID_FIELD", _set("yesterday", "received_at")),
    ("INVALID_FIELD", _set("2", "seq")),
    ("UNKNOWN_TYPE", _set("WIRE", "type")),
    ("UNKNOWN_TYPE", _set("transfer", "type")),
    ("UNKNOWN_SESSION", _set("S-NOPE", "session_id")),
    ("UNKNOWN_ACCOUNT", _set("A-999", "account_id")),
    ("UNKNOWN_ACCOUNT", lambda ev: (ev.__setitem__("rail", "INTERNAL"),
                                    ev["counterparty"].__setitem__("account_id", "A-888"))),
]


def two_accounts(rules_obj=None, cap=5, gap=1500, b1=100000, b2=50000):
    return start(S, [("A-1", "C-1", b1), ("A-2", "C-2", b2)], rules_obj or ruleset(), cap, gap)


@pytest.mark.parametrize("code,mut", INVALID_TRANSFERS,
                         ids=[f"{c}-{i}" for i, (c, _) in enumerate(INVALID_TRANSFERS)])
def test_invalid_transfer_rejected_and_seq_not_consumed(code, mut):
    bad = _mut(mut)()
    good = base_transfer()
    after = salary(S, 3, T(23, 5), 1)
    out = run_night([two_accounts(), bad, good, after], {})
    assert_ack(*out[0])
    assert_error(*out[1], 400, code)
    # the invalid event changed nothing and did not take seq 2's turn
    assert_body(*out[2], "APPROVE", ["NONE"], balance=99000)
    assert_body(*out[3], "APPROVE", ["NONE"], balance=99001)


def _other_type_invalid():
    c = customer("C-1")
    lg = login(S, 2, T(23, 0), False)
    cases = []
    e = copy.deepcopy(lg); e["success"] = "false"; cases.append(("INVALID_FIELD", e))
    e = copy.deepcopy(lg); del e["success"]; cases.append(("MISSING_FIELD", e))
    e = copy.deepcopy(lg); e["success"] = None; cases.append(("MISSING_FIELD", e))
    e = card(S, 2, T(23, 0), 50); e["entry_mode"] = "SWIPE"; cases.append(("INVALID_FIELD", e))
    e = card(S, 2, T(23, 0), 50); del e["merchant"]; cases.append(("MISSING_FIELD", e))
    e = card(S, 2, T(23, 0), 50); del e["card_id"]; cases.append(("MISSING_FIELD", e))
    e = verdict(S, 2, T(23, 0), 1, "MAYBE"); cases.append(("INVALID_FIELD", e))
    e = verdict(S, 2, T(23, 0), "1", "FRAUD"); cases.append(("INVALID_FIELD", e))
    e = verdict(S, 2, T(23, 0), 1, "FRAUD"); del e["ref_seq"]; cases.append(("MISSING_FIELD", e))
    e = cashout(S, 2, T(23, 0), 500); del e["agent_id"]; cases.append(("MISSING_FIELD", e))
    e = cashout(S, 2, T(23, 0), 500, acct="A-404"); cases.append(("UNKNOWN_ACCOUNT", e))
    e = salary(S, 2, T(23, 0), 0); cases.append(("INVALID_FIELD", e))
    e = salary(S, 2, T(23, 0), 100, acct="A-404"); cases.append(("UNKNOWN_ACCOUNT", e))
    e = remit(S, 2, T(23, 0), 100); del e["source_country"]; cases.append(("MISSING_FIELD", e))
    e = bill(S, 2, T(23, 0), 100); del e["biller_category"]; cases.append(("MISSING_FIELD", e))
    e = bill(S, 2, T(23, 0), 100); e["amount"] = 12.0 + 0.5; cases.append(("INVALID_FIELD", e))
    e = device_change(S, 2, T(23, 0)); del e["new_device_id"]; cases.append(("MISSING_FIELD", e))
    e = password_reset(S, 2, T(23, 0)); del e["method"]; cases.append(("MISSING_FIELD", e))
    e = beneficiary_add(S, 2, T(23, 0)); del e["beneficiary"]; cases.append(("MISSING_FIELD", e))
    e = sim_swap(S, 2, T(23, 0)); del e["customer"]; cases.append(("MISSING_FIELD", e))
    e = login(S, 2, T(23, 0), True); e["session_id"] = "S-OTHER"; cases.append(("UNKNOWN_SESSION", e))
    return cases


OTHER_INVALID = _other_type_invalid()


@pytest.mark.parametrize("code,bad", OTHER_INVALID,
                         ids=[f"{c}-{b['type']}-{i}" for i, (c, b) in enumerate(OTHER_INVALID)])
def test_invalid_other_types(code, bad):
    out = run_night([two_accounts(), bad, base_transfer()], {})
    assert_error(*out[1], 400, code)
    assert_body(*out[2], "APPROVE", ["NONE"], balance=99000)


@pytest.mark.parametrize("variant", ["memo_absent", "memo_null", "memo_empty", "extra_field",
                                     "internal_known", "first_seen_date"])
def test_valid_transfer_variants(variant):
    ev = base_transfer()
    if variant == "memo_absent":
        del ev["memo"]
    elif variant == "memo_null":
        ev["memo"] = None
    elif variant == "memo_empty":
        ev["memo"] = ""
    elif variant == "extra_field":
        ev["something_new"] = {"x": 1}
    elif variant == "internal_known":
        ev["rail"] = "INTERNAL"
        ev["counterparty"]["account_id"] = "A-2"
    elif variant == "first_seen_date":
        ev["counterparty"]["first_seen"] = "2026-01-02"
    out = run_night([two_accounts(), ev], {})
    assert_body(*out[1], "APPROVE", ["NONE"], balance=99000)


def test_memo_null_reads_missing():
    R = Rules()
    r1 = R.add("R-MISS", leaf("event.memo", "is_missing"), "HOLD", "SOCIAL_ENGINEERING_SCAM")
    r2 = R.add("R-NEQ", leaf("event.memo", "neq", "rent"), "DECLINE", "MULE_ACTIVITY",
               priority=20)
    a = base_transfer(memo=None)
    b = base_transfer(seq=3, memo="x")
    b["ts"] = b["received_at"] = T(23, 1)
    c = base_transfer(seq=4)
    del c["memo"]
    c["ts"] = c["received_at"] = T(23, 2)
    out = run_night([two_accounts(ruleset([r1, r2])), a, b, c], R.compiled)
    assert_body(*out[1], "HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-MISS"], balance=99000)
    assert_body(*out[2], "DECLINE", ["MULE_ACTIVITY"], ["R-NEQ"], balance=99000)
    assert_body(*out[3], "HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-MISS"], balance=98000)


def test_unknown_session_before_any_start():
    out = run_night([base_transfer()], {})
    assert_error(*out[0], 400, "UNKNOWN_SESSION")


# ====================================================================== idempotency
def test_duplicates_repeat_first_response_even_after_rules_update():
    R = Rules()
    decl = R.add("R-ALL", ALWAYS, "DECLINE", "MULE_ACTIVITY", stop=True)
    hold = R.add("R-H", leaf("event.amount", "gte", 5000), "HOLD", "ACCOUNT_TAKEOVER")
    st = two_accounts(ruleset([hold]))
    t2 = transfer(S, 2, T(23, 0), 1000)
    t3 = transfer(S, 3, T(23, 1), 6000)
    upd = rules_update(S, 4, T(23, 2), ruleset([decl], version="V-2"))
    t5 = transfer(S, 5, T(23, 3), 1000)
    out = run_night([st, t2, t3, upd, copy.deepcopy(t2), copy.deepcopy(t3), t5,
                     copy.deepcopy(st), copy.deepcopy(upd), copy.deepcopy(t5)], R.compiled)
    assert_body(*out[1], "APPROVE", ["NONE"], [], balance=99000)
    assert_body(*out[2], "HOLD", ["ACCOUNT_TAKEOVER"], ["R-H"], balance=93000)
    assert_ack(*out[3])
    assert out[4] == out[1]
    assert out[5] == out[2]
    assert_body(*out[6], "DECLINE", ["MULE_ACTIVITY"], ["R-ALL"], balance=93000)
    assert out[7] == out[0]
    assert out[8] == out[3]
    assert out[9] == out[6]


def test_duplicate_has_no_second_money_effect():
    out = run_night([two_accounts(), base_transfer(), base_transfer(), base_transfer(),
                     salary(S, 3, T(23, 5), 1)], {})
    assert out[1] == out[2] == out[3]
    assert_body(*out[4], "APPROVE", ["NONE"], balance=99001)


def test_duplicate_of_system_decline_repeats():
    t = transfer(S, 2, T(23, 0), 10 ** 9)
    out = run_night([two_accounts(), t, salary(S, 3, T(23, 1), 10 ** 9), copy.deepcopy(t)], {})
    assert_body(*out[1], "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], balance=100000)
    assert out[3] == out[1]


@pytest.mark.parametrize("change", ["amount", "memo", "type_login", "nested"])
def test_payload_mismatch(change):
    t = base_transfer()
    other = copy.deepcopy(t)
    if change == "amount":
        other["amount"] = 2000
    elif change == "memo":
        other["memo"] = "something else"
    elif change == "type_login":
        other = login(S, 2, T(23, 0), True)
    elif change == "nested":
        other["counterparty"]["account_id"] = "X-1"
    out = run_night([two_accounts(), t, other, salary(S, 3, T(23, 5), 1)], {})
    assert_body(*out[1], "APPROVE", ["NONE"], balance=99000)
    assert_error(*out[2], 409, "PAYLOAD_MISMATCH")
    assert_body(*out[3], "APPROVE", ["NONE"], balance=99001)


def test_payload_mismatch_non_money():
    lg = login(S, 2, T(23, 0), False)
    lg2 = copy.deepcopy(lg)
    lg2["success"] = True
    out = run_night([two_accounts(), lg, lg2], {})
    assert_ack(*out[1])
    assert_error(*out[2], 409, "PAYLOAD_MISMATCH")


# ====================================================================== ordering
def test_out_of_order_wave_processed_in_seq_order():
    st = start(S, [("A-1", "C-1", 10000)], ruleset())
    t2 = transfer(S, 2, T(23, 0), 6000)
    t3 = transfer(S, 3, T(23, 1), 6000)
    t4 = transfer(S, 4, T(23, 2), 3000)
    res = run_waves([[st], [t4, t3, t2], [session_end(S, 5, T(23, 3))]], {})
    assert_body(*res[(S, 2)][0], "APPROVE", ["NONE"], balance=4000)
    assert_body(*res[(S, 3)][0], "DECLINE", ["INSUFFICIENT_FUNDS"], balance=4000)
    assert_body(*res[(S, 4)][0], "APPROVE", ["NONE"], balance=1000)
    assert_ack(*res[(S, 5)][0])


def test_stale_seq_after_gap_given_up():
    R = Rules()
    r = R.add("R-C", {"all": [NEVER, leaf("f.out_count_10m", "gte", 1)]})
    st = start(S, [("A-1", "C-1", 100000)], ruleset([r]), gap=200)
    t2 = transfer(S, 2, T(23, 0), 5000)
    t3 = transfer(S, 3, T(23, 1), 1000)
    t4 = transfer(S, 4, T(23, 2), 1000)
    res = run_waves([[st], [t3], [t2], [t4]], R.compiled, pause_s=0.3)
    # seq 2 never arrived within the gap timeout: seq 3 is processed without it
    assert_body(*res[(S, 3)][0], "APPROVE", ["NONE"], [], balance=99000,
                facts={"f.out_count_10m": 0})
    assert_error(*res[(S, 2)][0], 409, "STALE_SEQ")
    # the given-up event is not in history and moved no money
    assert_body(*res[(S, 4)][0], "APPROVE", ["NONE"], [], balance=98000,
                facts={"f.out_count_10m": 1})


def test_stale_late_copy_after_sleep():
    st = start(S, [("A-1", "C-1", 100000)], ruleset(), gap=200)
    lg = login(S, 2, T(23, 0), False)
    t3 = transfer(S, 3, T(23, 1), 1000)
    res = run_waves([[st], [t3], [lg], [lg], [session_end(S, 4, T(23, 5))]], {}, pause_s=0.5)
    assert_body(*res[(S, 3)][0], "APPROVE", ["NONE"], balance=99000)
    for status, body in res[(S, 2)]:
        assert_error(status, body, 409, "STALE_SEQ")
    assert_ack(*res[(S, 4)][0])


# ====================================================================== money pipeline
def test_non_money_events_get_plain_ack_even_with_matching_rules():
    R = Rules()
    r = R.add("R-ALL", ALWAYS, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True, stop=True)
    st = two_accounts(ruleset([r]))
    evs = [st,
           login(S, 2, T(23, 0), False),
           device_change(S, 3, T(23, 1)),
           sim_swap(S, 4, T(23, 2)),
           password_reset(S, 5, T(23, 3)),
           beneficiary_add(S, 6, T(23, 4)),
           verdict(S, 7, T(23, 5), 2, "FRAUD"),
           rules_update(S, 8, T(23, 6), ruleset([r], version="V-2")),
           salary(S, 9, T(23, 7), 100),
           remit(S, 10, T(23, 8), 50),
           session_end(S, 11, T(23, 9))]
    out = run_night(evs, R.compiled)
    for i in (0, 1, 2, 3, 4, 5, 6, 7, 10):
        assert_ack(*out[i])
    # money coming in: APPROVE ["NONE"], no rules, credited
    assert_body(*out[8], "APPROVE", ["NONE"], [], [], balance=100100)
    assert_body(*out[9], "APPROVE", ["NONE"], [], [], balance=100150)


def test_default_used_when_no_rule_matches():
    R = Rules()
    r = R.add("R-BIG", leaf("event.amount", "gte", 50000), "HOLD", "MULE_ACTIVITY")
    out = run_night([two_accounts(ruleset([r])), transfer(S, 2, T(23, 0), 49999)], R.compiled)
    assert_body(*out[1], "APPROVE", ["NONE"], [], [], balance=100000 - 49999)


def test_single_matched_rule_gives_decision_and_reason():
    R = Rules()
    r = R.add("R-SE", leaf("event.memo", "contains_any", ["bonus"]), "HOLD",
              "SOCIAL_ENGINEERING_SCAM")
    out = run_night([two_accounts(ruleset([r])),
                     transfer(S, 2, T(23, 0), 1000, memo="Invest BONUS")], R.compiled)
    assert_body(*out[1], "HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-SE"], [], balance=99000)


def test_matched_rules_in_evaluation_order():
    R = Rules()
    a = R.add("R-9", ALWAYS, "APPROVE", "NONE", priority=5)
    b = R.add("R-10", ALWAYS, "APPROVE", "NONE", priority=5)
    c = R.add("R-0", ALWAYS, "APPROVE", "NONE", priority=7)
    d = R.add("R-X", ALWAYS, "APPROVE", "NONE", priority=1, enabled=False)
    out = run_night([two_accounts(ruleset([c, a, d, b])), base_transfer()], R.compiled)
    assert out[1][1]["matched_rules"] == ["R-10", "R-9", "R-0"]


def test_freeze_pipeline():
    R = Rules()
    rf = R.add("R-F", leaf("event.amount", "gte", 50000), "DECLINE", "ACCOUNT_TAKEOVER",
               freeze=True, stop=True, priority=1)
    rn = R.add("R-N", {"all": [leaf("event.amount", "gte", 40000),
                               leaf("event.amount", "lt", 50000)]},
               "DECLINE", "MULE_ACTIVITY", stop=True, priority=2)
    evs = [two_accounts(ruleset([rf, rn])),
           transfer(S, 2, T(23, 0), 45000),                 # decline, no freeze
           transfer(S, 3, T(23, 1), 1000),                  # still open
           transfer(S, 4, T(23, 2), 60000),                 # decline + freeze
           transfer(S, 5, T(23, 3), 10),
           transfer(S, 6, T(23, 4), 999999),                # frozen beats funds
           salary(S, 7, T(23, 5), 5000),                    # credited into frozen account
           remit(S, 8, T(23, 6), 1000),
           card(S, 9, T(23, 7), 1),
           bill(S, 10, T(23, 8), 1),
           cashout(S, 11, T(23, 9), 1),
           transfer(S, 12, T(23, 10), 1000, acct="A-2", cid="C-2"),
           login(S, 13, T(23, 11), True)]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "DECLINE", ["MULE_ACTIVITY"], ["R-N"], [], balance=100000)
    assert_body(*out[2], "APPROVE", ["NONE"], [], [], balance=99000)
    assert_body(*out[3], "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-F"], freeze("A-1"), balance=99000)
    for i in (4, 5, 8, 9, 10):
        assert_body(*out[i], "DECLINE", ["ACCOUNT_FROZEN"], [], [], balance=99000 if i < 6 else 105000)
    assert_body(*out[6], "APPROVE", ["NONE"], [], [], balance=104000)
    assert_body(*out[7], "APPROVE", ["NONE"], [], [], balance=105000)
    assert_body(*out[11], "APPROVE", ["NONE"], [], [], balance=49000)
    assert_ack(*out[12])


def test_frozen_by_freeze_rule_survives_rules_update():
    R = Rules()
    rf = R.add("R-F", ALWAYS, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True, stop=True)
    st = two_accounts(ruleset([rf]))
    out = run_night([st, base_transfer(),
                     rules_update(S, 3, T(23, 1), ruleset([], version="V-2")),
                     transfer(S, 4, T(23, 2), 5)], R.compiled)
    assert_body(*out[1], "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-F"], freeze("A-1"), balance=100000)
    assert_body(*out[3], "DECLINE", ["ACCOUNT_FROZEN"], [], [], balance=100000)


def test_insufficient_funds_before_rules():
    R = Rules()
    rf = R.add("R-F", leaf("event.amount", "gte", 5000), "DECLINE", "ACCOUNT_TAKEOVER",
               freeze=True, stop=True)
    evs = [start(S, [("A-1", "C-1", 1000)], ruleset([rf])),
           transfer(S, 2, T(23, 0), 5000),
           transfer(S, 3, T(23, 1), 1000),          # balance equal to amount: allowed
           transfer(S, 4, T(23, 2), 1),
           salary(S, 5, T(23, 3), 10),
           card(S, 6, T(23, 4), 10)]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], balance=1000)
    assert_body(*out[2], "APPROVE", ["NONE"], [], [], balance=0)
    assert_body(*out[3], "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], balance=0)
    assert_body(*out[4], "APPROVE", ["NONE"], [], [], balance=10)
    assert_body(*out[5], "APPROVE", ["NONE"], [], [], balance=0)


def test_hold_reserves_and_verdicts():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 10000), "HOLD", "MULE_ACTIVITY")
    rb = R.add("R-B", {"all": [NEVER, leaf("account.balance", "gte", 0)]}, priority=50)
    evs = [start(S, [("A-1", "C-1", 20000)], ruleset([rh, rb])),
           transfer(S, 2, T(23, 0), 15000),
           transfer(S, 3, T(23, 1), 6000),
           transfer(S, 4, T(23, 2), 5000),
           verdict(S, 5, T(23, 3), 2, "FRAUD"),
           salary(S, 6, T(23, 4), 1),
           verdict(S, 7, T(23, 5), 2, "LEGIT"),       # already resolved
           verdict(S, 8, T(23, 6), 2, "FRAUD"),       # repeated
           salary(S, 9, T(23, 7), 1),
           transfer(S, 10, T(23, 8), 1)]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "HOLD", ["MULE_ACTIVITY"], ["R-H"], [], balance=5000,
                facts={"account.balance": 20000})
    assert_body(*out[2], "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], balance=5000)
    assert_body(*out[3], "APPROVE", ["NONE"], [], [], balance=0, facts={"account.balance": 5000})
    for i in (4, 6, 7):
        assert_ack(*out[i])
    assert_body(*out[5], "APPROVE", ["NONE"], balance=15001)
    assert_body(*out[8], "APPROVE", ["NONE"], balance=15002)
    assert_body(*out[9], "APPROVE", ["NONE"], [], [], balance=15001,
                facts={"account.balance": 15002})


def test_legit_captures_and_credits_internal_receiver():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 10000), "HOLD", "MULE_ACTIVITY")
    evs = [two_accounts(ruleset([rh]), b1=50000, b2=1000),
           transfer(S, 2, T(23, 0), 20000, rail="INTERNAL", to="A-2"),
           salary(S, 3, T(23, 1), 1, acct="A-2", cid="C-2"),
           verdict(S, 4, T(23, 2), 2, "LEGIT"),
           salary(S, 5, T(23, 3), 1, acct="A-2", cid="C-2"),
           salary(S, 6, T(23, 4), 1),
           verdict(S, 7, T(23, 5), 2, "FRAUD"),           # resolved: no money effect
           salary(S, 8, T(23, 6), 1),
           salary(S, 9, T(23, 7), 1, acct="A-2", cid="C-2")]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "HOLD", ["MULE_ACTIVITY"], ["R-H"], [], balance=30000)
    assert_body(*out[2], "APPROVE", ["NONE"], balance=1001)
    assert_ack(*out[3])
    assert_body(*out[4], "APPROVE", ["NONE"], balance=21002)
    assert_body(*out[5], "APPROVE", ["NONE"], balance=30001)
    assert_ack(*out[6])
    assert_body(*out[7], "APPROVE", ["NONE"], balance=30002)
    assert_body(*out[8], "APPROVE", ["NONE"], balance=21003)


def test_fraud_releases_internal_hold_without_credit():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 10000), "HOLD", "MULE_ACTIVITY")
    evs = [two_accounts(ruleset([rh]), b1=50000, b2=1000),
           transfer(S, 2, T(23, 0), 20000, rail="INTERNAL", to="A-2"),
           verdict(S, 3, T(23, 1), 2, "FRAUD"),
           salary(S, 4, T(23, 2), 1, acct="A-2", cid="C-2"),
           salary(S, 5, T(23, 3), 1)]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "HOLD", ["MULE_ACTIVITY"], ["R-H"], balance=30000)
    assert_body(*out[3], "APPROVE", ["NONE"], balance=1001)
    assert_body(*out[4], "APPROVE", ["NONE"], balance=50001)


def test_approved_internal_credits_immediately_declined_does_not():
    R = Rules()
    rd = R.add("R-D", leaf("event.amount", "eq", 777), "DECLINE", "MULE_ACTIVITY")
    evs = [two_accounts(ruleset([rd]), b1=50000, b2=1000),
           transfer(S, 2, T(23, 0), 5000, rail="INTERNAL", to="A-2"),
           transfer(S, 3, T(23, 1), 777, rail="INTERNAL", to="A-2"),
           transfer(S, 4, T(23, 2), 6000, acct="A-2", cid="C-2"),   # spends the credit
           salary(S, 5, T(23, 3), 1, acct="A-2", cid="C-2")]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "APPROVE", ["NONE"], [], [], balance=45000)
    assert_body(*out[2], "DECLINE", ["MULE_ACTIVITY"], ["R-D"], [], balance=45000)
    assert_body(*out[3], "APPROVE", ["NONE"], [], [], balance=0)
    assert_body(*out[4], "APPROVE", ["NONE"], balance=1)


def test_hold_capacity_per_dhaka_hour():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")
    evs = [start(S, [("A-1", "C-1", 100000)], ruleset([rh]), cap=1),
           transfer(S, 2, T(23, 10), 1000),
           verdict(S, 3, T(23, 15), 2, "FRAUD"),              # does not restore capacity
           transfer(S, 4, T(23, 50), 2000),
           transfer(S, 5, T(23, 59, 59), 1000),
           transfer(S, 6, T(0, 0, 0, day=11), 1500),          # new Dhaka clock hour
           transfer(S, 7, T(0, 30, day=11), 1000),
           verdict(S, 8, T(0, 31, day=11), 4, "FRAUD"),       # stored decision was APPROVE
           salary(S, 9, T(0, 32, day=11), 1),
           transfer(S, 10, T(0, 33, day=11), 999)]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "HOLD", ["ACCOUNT_TAKEOVER"], ["R-H"], [], balance=99000)
    assert_ack(*out[2])
    assert_body(*out[3], "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], [], balance=98000)
    assert_body(*out[4], "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], [], balance=97000)
    assert_body(*out[5], "HOLD", ["ACCOUNT_TAKEOVER"], ["R-H"], [], balance=95500)
    assert_body(*out[6], "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], [], balance=94500)
    assert_ack(*out[7])
    assert_body(*out[8], "APPROVE", ["NONE"], balance=94501)
    assert_body(*out[9], "APPROVE", ["NONE"], [], [], balance=93502)


def test_only_final_holds_use_capacity():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")
    evs = [start(S, [("A-1", "C-1", 100000)], ruleset([rh]), cap=2),
           transfer(S, 2, T(23, 1), 1000),
           transfer(S, 3, T(23, 2), 500),                 # approve, uses nothing
           transfer(S, 4, T(23, 3), 10 ** 7),             # insufficient, uses nothing
           transfer(S, 5, T(23, 4), 1000),
           transfer(S, 6, T(23, 5), 1000)]
    out = run_night(evs, R.compiled)
    assert out[1][1]["decision"] == "HOLD"
    assert out[2][1]["decision"] == "APPROVE"
    assert out[3][1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert_body(*out[4], "HOLD", ["ACCOUNT_TAKEOVER"], ["R-H"], balance=97500)
    assert_body(*out[5], "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], balance=96500)


def test_capacity_exceeded_internal_counts_as_approved():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")
    evs = [two_accounts(ruleset([rh]), cap=0, b2=0),
           transfer(S, 2, T(23, 0), 3000, rail="INTERNAL", to="A-2"),
           salary(S, 3, T(23, 1), 1, acct="A-2", cid="C-2")]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], [], balance=97000)
    assert_body(*out[2], "APPROVE", ["NONE"], balance=3001)


def test_verdict_on_future_or_non_money_seq_has_no_effect():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")
    evs = [start(S, [("A-1", "C-1", 100000)], ruleset([rh])),
           login(S, 2, T(23, 0), True),
           verdict(S, 3, T(23, 1), 2, "FRAUD"),
           verdict(S, 4, T(23, 2), 5, "FRAUD"),           # still in the future
           transfer(S, 5, T(23, 3), 10000),
           verdict(S, 6, T(23, 4), 99, "LEGIT"),          # never processed
           salary(S, 7, T(23, 5), 1)]
    out = run_night(evs, R.compiled)
    assert_body(*out[4], "HOLD", ["ACCOUNT_TAKEOVER"], ["R-H"], balance=90000)
    for i in (1, 2, 3, 5):
        assert_ack(*out[i])
    assert_body(*out[6], "APPROVE", ["NONE"], balance=90001)


def test_fraud_verdict_marks_payee_confirmed_fraud():
    R = Rules()
    rc = R.add("R-CF", leaf("counterparty.confirmed_fraud", "eq", True), "DECLINE",
               "SOCIAL_ENGINEERING_SCAM", stop=True)
    evs = [two_accounts(ruleset([rc])),
           transfer(S, 2, T(23, 0), 10000, to="X-9"),
           verdict(S, 3, T(23, 1), 2, "FRAUD"),
           transfer(S, 4, T(23, 2), 5000, acct="A-2", cid="C-2", to="X-9"),
           salary(S, 5, T(23, 3), 1),
           transfer(S, 6, T(23, 4), 100, to="X-8"),
           verdict(S, 7, T(23, 5), 2, "FRAUD"),
           transfer(S, 8, T(23, 6), 100, to="X-9"),
           card(S, 9, T(23, 7), 100)]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "APPROVE", ["NONE"], [], [], balance=90000,
                facts={"counterparty.confirmed_fraud": False})
    assert_ack(*out[2])
    assert_body(*out[3], "DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["R-CF"], [], balance=50000,
                facts={"counterparty.confirmed_fraud": True})
    assert_body(*out[4], "APPROVE", ["NONE"], balance=90001)       # approved stays debited
    assert_body(*out[5], "APPROVE", ["NONE"], [], [], balance=89901,
                facts={"counterparty.confirmed_fraud": False})
    assert_ack(*out[6])
    assert_body(*out[7], "DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["R-CF"], [], balance=89901)
    assert_body(*out[8], "APPROVE", ["NONE"], [], [], balance=89801,
                facts={"counterparty.confirmed_fraud": None})


def test_fraud_verdict_on_declined_transfer_still_marks_payee():
    R = Rules()
    rd = R.add("R-D", leaf("event.amount", "eq", 4242), "DECLINE", "MULE_ACTIVITY")
    rc = R.add("R-CF", leaf("counterparty.confirmed_fraud", "eq", True), "HOLD",
               "MULE_ACTIVITY", priority=20)
    evs = [two_accounts(ruleset([rd, rc])),
           transfer(S, 2, T(23, 0), 4242, to="X-5"),
           verdict(S, 3, T(23, 1), 2, "FRAUD"),
           transfer(S, 4, T(23, 2), 100, acct="A-2", cid="C-2", to="X-5")]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "DECLINE", ["MULE_ACTIVITY"], ["R-D"], balance=100000)
    assert_body(*out[3], "HOLD", ["MULE_ACTIVITY"], ["R-CF"], [], balance=49900)


# ====================================================================== facts
def test_facts_only_from_enabled_rules_never_event_fields():
    R = Rules()
    ra = R.add("R-A", {"all": [leaf("event.amount", "gte", 1), leaf("f.out_count_10m", "gte", 0)]},
               stop=True, priority=1)
    rb = R.add("R-B", leaf("f.out_sum_60m", "gte", 0), "DECLINE", "MULE_ACTIVITY",
               priority=2, enabled=False)
    rc = R.add("R-C", {"any": [leaf("event.rail", "eq", "NPSB"),
                               {"not": leaf("f.failed_logins_30m", "gte", 5)},
                               leaf("txn.hour", "eq", 3)]}, priority=3)
    out = run_night([two_accounts(ruleset([ra, rb, rc])), base_transfer()], R.compiled)
    # R-C is never evaluated (R-A stops) but its facts are still reported
    assert_body(*out[1], "APPROVE", ["NONE"], ["R-A"], [], balance=99000,
                facts={"f.out_count_10m": 0, "f.failed_logins_30m": 0, "txn.hour": 23})


def test_facts_with_only_event_fields_is_empty():
    R = Rules()
    r = R.add("R-A", leaf("event.amount", "gte", 10 ** 6), "HOLD", "MULE_ACTIVITY")
    out = run_night([two_accounts(ruleset([r])), base_transfer()], R.compiled)
    assert out[1][1].get("facts", {}) == {}


def test_undefined_keyword_is_missing_and_not_around_it_matches():
    R = Rules()
    r = R.add("R-U", {"not": leaf("f.risk_score", "gte", 1)}, "HOLD", "CARD_TESTING")
    r2 = R.add("R-U2", leaf("f.failed_logins_15m", "gte", 0), "DECLINE", "MULE_ACTIVITY",
               priority=20)
    out = run_night([two_accounts(ruleset([r, r2])), base_transfer()], R.compiled)
    assert_body(*out[1], "HOLD", ["CARD_TESTING"], ["R-U"], [], balance=99000)
    facts = out[1][1].get("facts") or {}
    assert facts.get("f.risk_score") is None
    assert facts.get("f.failed_logins_15m") is None
    assert set(facts) <= {"f.risk_score", "f.failed_logins_15m"}


def test_facts_follow_live_ruleset_and_see_history_before_update():
    R = Rules()
    r1 = R.add("R-1", leaf("f.out_sum_60m", "gte", 10 ** 9))
    r2 = R.add("R-2", {"all": [leaf("f.failed_logins_30m", "gte", 2),
                               leaf("f.cashouts_10m", "gte", 0)]}, "HOLD", "ACCOUNT_TAKEOVER")
    evs = [two_accounts(ruleset([r1])),
           login(S, 2, T(22, 50), False),
           login(S, 3, T(22, 55), False),
           login(S, 4, T(22, 56), False, cid="C-2"),
           transfer(S, 5, T(23, 0), 1000),
           rules_update(S, 6, T(23, 1), ruleset([r2], version="V-2")),
           transfer(S, 7, T(23, 2), 1000),
           transfer(S, 8, T(23, 25), 1000)]           # 22:55 is exactly 30 minutes before
    out = run_night(evs, R.compiled)
    assert_body(*out[4], "APPROVE", ["NONE"], [], balance=99000, facts={"f.out_sum_60m": 0})
    assert_ack(*out[5])
    assert_body(*out[6], "HOLD", ["ACCOUNT_TAKEOVER"], ["R-2"], [], balance=98000,
                facts={"f.failed_logins_30m": 2, "f.cashouts_10m": 0})
    assert_body(*out[7], "APPROVE", ["NONE"], [], [], balance=97000,
                facts={"f.failed_logins_30m": 1, "f.cashouts_10m": 0})


def test_history_includes_declined_events_but_not_invalid_ones():
    R = Rules()
    rf = R.add("R-F", leaf("event.amount", "eq", 31337), "DECLINE", "ACCOUNT_TAKEOVER",
               freeze=True)
    rc = R.add("R-C", {"all": [NEVER, leaf("f.out_count_10m", "gte", 0),
                               leaf("f.out_sum_15m", "gte", 0)]}, priority=99)
    bad = transfer(S, 3, T(23, 1), 0)
    evs = [two_accounts(ruleset([rf, rc]), b1=40000),
           transfer(S, 2, T(23, 0), 10 ** 6),          # INSUFFICIENT_FUNDS, still history
           bad,                                        # 400: not history
           bill(S, 3, T(23, 1), 100),
           transfer(S, 4, T(23, 2), 31337),            # declined + freeze
           card(S, 5, T(23, 3), 5),                    # frozen, still history
           transfer(S, 6, T(23, 4), 1, acct="A-2", cid="C-2")]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], balance=40000)
    assert_error(*out[2], 400, "INVALID_FIELD")
    assert_body(*out[3], "APPROVE", ["NONE"], [], [], balance=39900,
                facts={"f.out_count_10m": 1, "f.out_sum_15m": 10 ** 6})
    assert_body(*out[4], "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-F"], freeze("A-1"), balance=39900,
                facts={"f.out_count_10m": 2, "f.out_sum_15m": 10 ** 6 + 100})
    assert_body(*out[5], "DECLINE", ["ACCOUNT_FROZEN"], [], [], balance=39900)
    assert_body(*out[6], "APPROVE", ["NONE"], [], [], balance=49999,
                facts={"f.out_count_10m": 0, "f.out_sum_15m": 0})


def test_frozen_declined_event_counts_in_history():
    R = Rules()
    rf = R.add("R-F", leaf("event.amount", "eq", 31337), "DECLINE", "ACCOUNT_TAKEOVER",
               freeze=True)
    rc = R.add("R-C", {"all": [NEVER, leaf("f.payers_60m", "gte", 0)]}, priority=99)
    evs = [two_accounts(ruleset([rf, rc])),
           transfer(S, 2, T(23, 0), 31337, to="X-0"),
           transfer(S, 3, T(23, 1), 10, to="X-3"),                    # frozen decline
           transfer(S, 4, T(23, 2), 10, acct="A-2", cid="C-2", to="X-3")]
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-F"], freeze("A-1"), balance=100000)
    assert_body(*out[2], "DECLINE", ["ACCOUNT_FROZEN"], [], [], balance=100000)
    assert_body(*out[3], "APPROVE", ["NONE"], [], [], balance=49990, facts={"f.payers_60m": 1})


BUILTINS = ["account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
            "counterparty.is_new", "counterparty.first_seen_days",
            "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add"]


def test_builtin_facts():
    R = Rules()
    r = R.add("R-B", {"all": [NEVER] + [leaf(b, "is_missing") for b in BUILTINS]})
    c2 = customer("C-2", avg=0, home="Khulna")
    evs = [two_accounts(ruleset([r]), b2=10 ** 10),
           beneficiary_add(S, 2, T(0, 10, 0, day=11), acct="X-9"),
           beneficiary_add(S, 3, T(0, 25, 30, day=11), acct="X-9"),
           beneficiary_add(S, 4, T(0, 27, 0, day=11), cid="C-2", acct="X-9"),
           transfer(S, 5, T(0, 30, 0, day=11), 10001, to="X-9", first_seen="2026-12-10"),
           card(S, 6, T(0, 40, day=11), 500),
           bill(S, 7, T(1, 5, day=11), 7, acct="A-2", cid="C-2", cust=c2),
           cashout(S, 8, T(1, 6, day=11), 5_000_000_000, acct="A-2", cid="C-2", cust=c2,
                   geo="Khulna"),
           transfer(S, 9, T(1, 59, 59, day=11), 100, to="X-7", geo="Rajshahi"),
           transfer(S, 10, T(2, 0, day=11), 100, to="X-9", geo="rajshahi",
                    first_seen="2026-12-01")]
    out = run_night(evs, R.compiled)
    f5 = out[4][1]["facts"]
    assert f5 == {"account.balance": 100000, "txn.hour": 0, "txn.geo_is_home": False,
                  "txn.amount_pct_of_monthly_avg": 33, "counterparty.is_new": False,
                  "counterparty.first_seen_days": 1, "counterparty.confirmed_fraud": False,
                  "counterparty.mins_since_beneficiary_add": 4}
    f6 = out[5][1]["facts"]
    assert f6 == {"account.balance": 89999, "txn.hour": 0, "txn.geo_is_home": None,
                  "txn.amount_pct_of_monthly_avg": 1, "counterparty.is_new": None,
                  "counterparty.first_seen_days": None, "counterparty.confirmed_fraud": None,
                  "counterparty.mins_since_beneficiary_add": None}
    f7 = out[6][1]["facts"]
    assert f7["txn.amount_pct_of_monthly_avg"] == 700
    assert f7["txn.hour"] == 1 and f7["txn.geo_is_home"] is None
    assert f7["account.balance"] == 10 ** 10
    f8 = out[7][1]["facts"]
    assert f8["txn.geo_is_home"] is True
    assert f8["txn.amount_pct_of_monthly_avg"] == 500_000_000_000
    assert f8["account.balance"] == 10 ** 10 - 7
    assert f8["counterparty.is_new"] is None
    f9 = out[8][1]["facts"]
    assert f9["txn.hour"] == 1 and f9["txn.geo_is_home"] is True
    assert f9["counterparty.is_new"] is True and f9["counterparty.first_seen_days"] is None
    assert f9["counterparty.mins_since_beneficiary_add"] is None
    assert f9["txn.amount_pct_of_monthly_avg"] == 0
    f10 = out[9][1]["facts"]
    assert f10["txn.hour"] == 2 and f10["txn.geo_is_home"] is False
    assert f10["counterparty.first_seen_days"] == 10 and f10["counterparty.is_new"] is False
    assert f10["counterparty.mins_since_beneficiary_add"] == 94


def test_builtins_drive_decisions_night_hour():
    R = Rules()
    r = R.add("R-NIGHT", {"all": [leaf("txn.hour", "in", [0, 1, 2, 3]),
                                  leaf("counterparty.is_new", "eq", True),
                                  leaf("txn.amount_pct_of_monthly_avg", "gte", 200)]},
              "HOLD", "SOCIAL_ENGINEERING_SCAM")
    one = R.add("R-ONE", leaf("counterparty.is_new", "eq", 1), "DECLINE", "MULE_ACTIVITY",
                priority=1)
    evs = [two_accounts(ruleset([r, one]), b1=200000),
           transfer(S, 2, T(23, 59, 59), 60000),       # hour 23
           transfer(S, 3, T(0, 0, day=11), 60000),     # hour 0, 200 percent
           transfer(S, 4, T(0, 1, day=11), 59999)]     # 199 percent
    out = run_night(evs, R.compiled)
    assert_body(*out[1], "APPROVE", ["NONE"], [], [], balance=140000)
    assert_body(*out[2], "HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-NIGHT"], [], balance=80000)
    assert_body(*out[3], "APPROVE", ["NONE"], [], [], balance=20001)


# ====================================================================== concurrency
def test_rush_of_withdrawals_never_overspends():
    st = start(S, [("A-1", "C-1", 100000)], ruleset())
    ts = [transfer(S, s, T(23, 0, s), 20000) if s % 2 else card(S, s, T(23, 0, s), 20000)
          for s in range(2, 10)]
    wave = list(reversed(ts)) + [copy.deepcopy(ts[1])]
    res = run_waves([[st], wave, [salary(S, 10, T(23, 1), 1)]], {})
    expected = {2: 80000, 3: 60000, 4: 40000, 5: 20000, 6: 0}
    for s in range(2, 10):
        status, body = res[(S, s)][0]
        if s in expected:
            assert_body(status, body, "APPROVE", ["NONE"], [], [], balance=expected[s])
        else:
            assert_body(status, body, "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], balance=0)
    assert len(res[(S, 3)]) == 2 and res[(S, 3)][0] == res[(S, 3)][1]
    assert_body(*res[(S, 10)][0], "APPROVE", ["NONE"], balance=1)


def test_rush_with_holds_reserves_in_seq_order():
    R = Rules()
    rh = R.add("R-H", leaf("event.amount", "gte", 30000), "HOLD", "MULE_ACTIVITY")
    st = start(S, [("A-1", "C-1", 100000)], ruleset([rh]), cap=2)
    amounts = {2: 30000, 3: 30000, 4: 30000, 5: 5000, 6: 6000, 7: 4000}
    wave = [transfer(S, s, T(23, 0, s), a) for s, a in sorted(amounts.items(), reverse=True)]
    res = run_waves([[st], wave], R.compiled)
    assert_body(*res[(S, 2)][0], "HOLD", ["MULE_ACTIVITY"], ["R-H"], balance=70000)
    assert_body(*res[(S, 3)][0], "HOLD", ["MULE_ACTIVITY"], ["R-H"], balance=40000)
    assert_body(*res[(S, 4)][0], "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], balance=10000)
    assert_body(*res[(S, 5)][0], "APPROVE", ["NONE"], balance=5000)
    assert_body(*res[(S, 6)][0], "DECLINE", ["INSUFFICIENT_FUNDS"], balance=5000)
    assert_body(*res[(S, 7)][0], "APPROVE", ["NONE"], balance=1000)


def test_two_sessions_in_same_wave_are_isolated():
    R = Rules()
    rf = R.add("R-F", leaf("event.amount", "gte", 50000), "DECLINE", "ACCOUNT_TAKEOVER",
               freeze=True, stop=True)
    rc = R.add("R-CF", leaf("counterparty.confirmed_fraud", "eq", True), "HOLD",
               "MULE_ACTIVITY", priority=20)
    rs = ruleset([rf, rc])
    A, B = "S-A", "S-B"
    sa = start(A, [("A-1", "C-1", 100000)], rs)
    sb = start(B, [("A-1", "C-1", 70000)], rs)
    w2 = [transfer(A, 2, T(23, 0), 60000, to="X-1"), transfer(B, 2, T(23, 0), 1000, to="X-1"),
          verdict(A, 3, T(23, 1), 2, "FRAUD"), login(B, 3, T(23, 1), False)]
    w3 = [transfer(A, 4, T(23, 2), 10, to="X-1"), transfer(B, 4, T(23, 2), 10, to="X-1"),
          transfer(B, 5, T(23, 3), 20, to="X-2")]
    res = run_waves([[sa, sb], w2, w3], R.compiled)
    assert_body(*res[(A, 2)][0], "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-F"], freeze("A-1"),
                balance=100000)
    assert_body(*res[(B, 2)][0], "APPROVE", ["NONE"], [], [], balance=69000)
    assert_ack(*res[(A, 3)][0])
    assert_ack(*res[(B, 3)][0])
    assert_body(*res[(A, 4)][0], "DECLINE", ["ACCOUNT_FROZEN"], [], [], balance=100000)
    # B is not frozen and X-1 is not confirmed fraud in B
    assert_body(*res[(B, 4)][0], "APPROVE", ["NONE"], [], [], balance=68990,
                facts={"counterparty.confirmed_fraud": False})
    assert_body(*res[(B, 5)][0], "APPROVE", ["NONE"], [], [], balance=68970)
