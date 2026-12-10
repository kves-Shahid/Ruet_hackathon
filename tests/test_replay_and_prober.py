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
