"""Order-invariance replays and the deterministic translation checks."""
import pytest

from app import prober
from app.replay import ORDERS, replay_night

R03 = ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and "
       "their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, "
       "and keep checking the rest.")


@pytest.mark.parametrize("order", ORDERS)
def test_every_delivery_order_gives_the_same_night(order):
    r = replay_night("night0", order)
    assert r["pass"], r["diffs"]
    assert r["final_balances"] == {"S-014": {"A-113": 65000}}


def test_injected_boundary_bug_is_visible_then_caught_by_prober():
    bug = replay_night("night0", "grader", inject="gte_to_gt")
    assert not bug["pass"] and [d["seq"] for d in bug["diffs"]] == [6]
    assert replay_night("night0", "reversed", inject="gte_to_gt", verify=True)["pass"]


def test_injected_stop_bug_is_repaired_from_outcome_words():
    assert replay_night("night0", "grader", inject="drop_stop", verify=True)["pass"]


def test_boundary_phrases():
    t = ("hold it as card testing and keep checking the rest when the amount is more than 5, "
         "at least 10, no more than 20, less than 30, 40 Taka or more, and 50 minutes ago or less, "
         'and the memo contains any of these, ignoring case: "at least 99"')
    assert prober.boundaries(t) == [("gt", 5), ("gte", 10), ("lte", 20), ("lt", 30), ("gte", 40), ("lte", 50)]


def test_window_numbers_are_not_thresholds():
    assert prober.boundaries(R03) == [("gte", 2), ("lte", 60)]


def test_outcome_words():
    assert prober.parse_outcome(R03) == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER",
                                         "freeze": False, "stop": False}
    t = "Approve it with no fraud reason, and don't check any further rules, if the memo is \"decline it\"."
    assert prober.parse_outcome(t) == {"decision": "APPROVE", "reason": "NONE", "freeze": False, "stop": True}


def test_ambiguous_number_is_not_auto_repaired():
    t = "Decline it as mule activity and keep checking the rest when the count is 3 or more and the hour is 3 or less."
    rule = {"when": {"all": [{"fact": "f.out_count_10m", "op": "gt", "value": 3},
                             {"fact": "txn.hour", "op": "lte", "value": 3}]},
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}
    fixed, rep = prober.repair(t, rule)
    assert fixed["when"]["all"][0]["op"] == "gt"   # left for the model re-ask, not guessed
    assert not rep.ok


def test_prober_raises_no_false_alarm_on_correct_translations():
    import json
    with open("fixtures/eval_rules.json", encoding="utf-8") as fh:
        cases = json.load(fh)
    from app.compiler import normalize
    for c in cases:
        rule = normalize(c["expected"])
        rep = prober.probe(c["text"], rule)
        assert rep.ok and not rep.outcome_fixes, (c["id"], rep.as_dict())
        assert prober.repair(c["text"], rule)[0] == rule, c["id"]


def test_keyword_near_misses_resolve_and_undefined_is_confirmed_once():
    import asyncio
    import time
    from app.compiler import Compiler, resolve_keyword

    assert resolve_keyword("f.mins_since_beneficiary_add") == "counterparty.mins_since_beneficiary_add"
    assert resolve_keyword("counterparty.bank") == "event.counterparty.bank"
    assert resolve_keyword("risk_score") is None
    text = ("Hold it as card testing and keep checking the rest when the largest card payment on the "
            "same card in the 30 minutes before this one, not counting this one, is less than 200.")
    answers = [{"fact": "UNDEFINED", "op": "lt", "value": 200},
               {"fact": "f.card_max_30m", "op": "lt", "value": 200}]
    seen = []

    class Scripted(Compiler):
        async def compile_rule_raw(self, text, deadline, feedback=None):
            seen.append(feedback)
            return {"when": answers[len(seen) - 1], "decision": "HOLD", "reason": "CARD_TESTING",
                    "freeze": False, "stop": False}
    c = Scripted()
    c.parallel = 1                           # sequential: UNDEFINED, then a re-ask with hints
    rule = asyncio.run(c.compile_text(text, time.monotonic() + 5))
    assert rule["when"] == {"fact": "f.card_max_30m", "op": "lt", "value": 200}
    assert seen[0] is None and "f.card_max_30m" in seen[1]


def test_parallel_translations_first_passing_wins_and_agreeing_undefined_is_accepted():
    import asyncio
    import time
    from app.compiler import Compiler
    good = {"fact": "f.small_card_10m", "op": "gte", "value": 3}
    text = ("Decline it as card testing and keep checking the rest when the same card has made at least 3 "
            "card payments of 100 Taka or less in the 10 minutes before this one.")

    class Mixed(Compiler):
        n = 0

        async def compile_rule_raw(self, text, deadline, feedback=None):
            Mixed.n += 1
            when = {"fact": "f.card_10m", "op": "gte", "value": 3} if Mixed.n == 1 else good
            if Mixed.n == 1:
                await asyncio.sleep(0.01)
            return {"when": when, "decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False,
                    "stop": False}
    assert asyncio.run(Mixed().compile_text(text, time.monotonic() + 5))["when"] == good

    calls = []

    class Undefined(Compiler):
        async def compile_rule_raw(self, text, deadline, feedback=None):
            calls.append(feedback)
            return {"when": {"fact": "UNDEFINED", "op": "gt", "value": 70}, "decision": "DECLINE",
                    "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}
    t2 = "Decline it as an account takeover and keep checking the rest when the risk score is more than 70."
    c = Undefined()
    rule = asyncio.run(c.compile_text(t2, time.monotonic() + 5))
    assert rule["when"]["fact"] == "UNDEFINED" and len(calls) == 2 and t2 in c.cache


def test_unknown_keyword_left_after_reask_reads_missing():
    import asyncio
    import time
    from app.compiler import Compiler
    text = "Decline it as an account takeover and keep checking the rest when the risk score is more than 70."

    class Stubborn(Compiler):
        async def compile_rule_raw(self, text, deadline, feedback=None):
            return {"when": {"fact": "risk_score", "op": "gt", "value": 70}, "decision": "DECLINE",
                    "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}
    rule = asyncio.run(Stubborn().compile_text(text, time.monotonic() + 5))
    assert rule["when"]["fact"] == "UNDEFINED"


def test_simplified_double_negation_is_rejected():
    t = ('If it is not the case that the payment memo is not equal to "Cash", then decline it as an account '
         "takeover, and don't check any further rules.")
    then = {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
    simplified = {"when": {"fact": "event.memo", "op": "eq", "value": "Cash"}, "then": then, "stop": True}
    faithful = {"when": {"not": {"fact": "event.memo", "op": "neq", "value": "Cash"}}, "then": then, "stop": True}
    assert not prober.probe(t, simplified).ok
    assert prober.probe(t, faithful).ok


def test_negated_in_is_reasked_not_crashed():
    import asyncio
    import time
    from app.compiler import Compiler
    t = 'If the payment memo is none of these: "Cash", then decline it as an account takeover, and don\'t check any further rules.'
    answers = iter([{"not": {"fact": "event.memo", "op": "in", "value": ["Cash"]}}] * 2
                   + [{"fact": "event.memo", "op": "not_in", "value": ["Cash"]}] * 4)

    class S(Compiler):
        async def compile_rule_raw(self, text, deadline, feedback=None):
            return {"when": next(answers), "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER",
                    "freeze": False, "stop": True}
    rule = asyncio.run(S().compile_text(t, time.monotonic() + 5))
    assert rule["when"] == {"fact": "event.memo", "op": "not_in", "value": ["Cash"]}
