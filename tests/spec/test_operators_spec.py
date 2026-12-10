"""Rule Language §1.2-§1.4: conditions, operators, strict types, missing facts,
and rule selection order. Derived only from the specification."""
import random
import unicodedata

import pytest

from app.engine import MISSING, eval_cond, select_rules


def ev(cond, facts):
    return eval_cond(cond, lambda name: facts.get(name, MISSING))


def L(op, fact_value, value):
    """Evaluate one leaf with fact `x` bound to fact_value (MISSING = absent)."""
    facts = {} if fact_value is MISSING else {"x": fact_value}
    return ev({"fact": "x", "op": op, "value": value}, facts)


BIG = 2 ** 53  # 9007199254740992; BIG + 1 is not representable as a float


# ---------------------------------------------------------------- eq / neq
@pytest.mark.parametrize("fact,value,expected", [
    ("abc", "abc", True),
    ("abc", "ABC", False),              # case-sensitive
    ("abc", " abc", False),             # no trimming
    ("abc ", "abc", False),
    ("", "", True),                     # empty string is present
    (5, 5, True),
    (5, 6, False),
    (True, True, True),
    (False, False, True),
    (True, False, False),
    (True, 1, False),                   # booleans are not numbers
    (1, True, False),
    (False, 0, False),
    (0, False, False),
    ("7000", 7000, False),              # the string "7000" is not the number 7000
    (7000, "7000", False),
    (BIG + 1, BIG, False),              # >32-bit, exact integer comparison
    (BIG + 1, BIG + 1, True),
    (2 ** 40, 2 ** 40, True),
])
def test_eq(fact, value, expected):
    assert L("eq", fact, value) is expected


@pytest.mark.parametrize("fact,value,expected", [
    ("abc", "abc", False),
    ("abc", "ABC", True),
    ("abc", "abd", True),
    (5, 6, True),
    (5, 5, False),
    (True, False, True),
    (True, 1, False),                   # type mismatch -> leaf false, even for neq
    (1, True, False),
    ("7000", 7000, False),
    (7000, "7000", False),
    (BIG + 1, BIG, True),
])
def test_neq(fact, value, expected):
    assert L("neq", fact, value) is expected


# ---------------------------------------------------------------- ordering
@pytest.mark.parametrize("op,fact,value,expected", [
    ("gt", 10, 9, True), ("gt", 10, 10, False), ("gt", 10, 11, False),
    ("gte", 10, 10, True), ("gte", 10, 11, False), ("gte", 11, 10, True),
    ("lt", 9, 10, True), ("lt", 10, 10, False), ("lt", 11, 10, False),
    ("lte", 10, 10, True), ("lte", 9, 10, True), ("lte", 11, 10, False),
    ("gt", -4, -5, True), ("lte", -5, -5, True),
    ("gt", BIG + 1, BIG, True), ("gte", BIG, BIG + 1, False),
    ("lt", BIG, BIG + 1, True), ("lte", BIG + 1, BIG, False),
    ("gt", 5_000_000_000, 4_999_999_999, True),
])
def test_numeric(op, fact, value, expected):
    assert L(op, fact, value) is expected


@pytest.mark.parametrize("op", ["gt", "gte", "lt", "lte"])
@pytest.mark.parametrize("fact", [True, False, "100", "5", "", None])
def test_numeric_non_number_fact_is_false(op, fact):
    fv = MISSING if fact is None else fact
    assert L(op, fv, 0) is False
    assert L(op, fv, 1) is False
    assert L(op, fv, -1) is False


# ---------------------------------------------------------------- in / not_in
@pytest.mark.parametrize("fact,values,expected", [
    ("NPSB", ["NPSB", "RTGS"], True),
    ("BEFTN", ["NPSB", "RTGS"], False),
    ("npsb", ["NPSB"], False),
    (3, [1, 2, 3], True),
    (1, [True], False),            # element of a different type never equals
    (True, [1], False),
    (0, [False], False),
    ("1", [1], False),
    (1, ["1"], False),
    (True, [True, 1], True),
    (1, [True, 1], True),
    ("x", [], False),              # empty list: in is false
    (BIG + 1, [BIG], False),
])
def test_in(fact, values, expected):
    assert L("in", fact, values) is expected


@pytest.mark.parametrize("fact,values,expected", [
    ("NPSB", ["NPSB", "RTGS"], False),
    ("BEFTN", ["NPSB", "RTGS"], True),
    ("BD", ["BD"], False),
    ("bd", ["BD"], True),
    (1, [True], True),             # different-type element never equals the fact
    (True, [1], True),
    ("1", [1], True),
    (1, [1, True], False),
    ("x", [], True),               # empty list: not_in is true
    (0, [], True),
    (BIG + 1, [BIG], True),
])
def test_not_in(fact, values, expected):
    assert L("not_in", fact, values) is expected


# ---------------------------------------------------------------- contains_any
def nfd(s):
    return unicodedata.normalize("NFD", s)


@pytest.mark.parametrize("fact,values,expected", [
    ("invest bonus", ["bonus"], True),
    ("Invest BONUS now", ["bonus"], True),           # lower-casing the fact
    ("invest bonus", ["BONUS"], True),               # lower-casing the value
    ("InVeSt", ["xx", "vEs"], True),
    ("rent", ["bonus", "lottery"], False),
    ("rent", [], False),                             # empty array is false
    ("rent", [""], True),                            # "" matches any present string
    ("", [""], True),
    ("", ["a"], False),
    ("Cash", ["cash out"], False),                   # substring of the fact, not vice versa
    (nfd("Café payment"), ["café"], True),           # NFC normalisation of the fact
    ("Café payment", [nfd("CAFÉ")], True),           # NFC normalisation of the value
    ("ো", ["ো"], True),              # Bangla: e-kar + aa-kar == o-kar under NFC
    ("টাকা পাঠাও", ["পাঠাও"], True),
    ("টাকা পাঠাও", ["বিকাশ"], False),
    ("STRASSE", ["straße"], False),                  # lower-casing, not case folding
])
def test_contains_any(fact, values, expected):
    assert L("contains_any", fact, values) is expected


@pytest.mark.parametrize("fact", [123, 0, True, False])
def test_contains_any_non_string_fact_false(fact):
    assert L("contains_any", fact, ["1", "", "true"]) is False


def test_contains_any_missing_false_even_with_empty_string():
    assert L("contains_any", MISSING, [""]) is False


# ---------------------------------------------------------------- is_missing
@pytest.mark.parametrize("fact,expected", [
    (MISSING, True),
    ("", False), (0, False), (False, False), ("x", False), (True, False),
])
@pytest.mark.parametrize("value", [None, True, 0, "anything", []])
def test_is_missing(fact, expected, value):
    assert L("is_missing", fact, value) is expected


# ---------------------------------------------------------------- missing facts
LEAVES_ON_MISSING = [
    ("eq", "x"), ("eq", 0), ("eq", False), ("eq", None),
    ("neq", "x"), ("neq", 0), ("neq", True),
    ("gt", 0), ("gte", 0), ("lt", 0), ("lte", 0), ("gte", -10 ** 12),
    ("in", ["x"]), ("in", []), ("not_in", ["x"]), ("not_in", []),
    ("contains_any", ["x"]), ("contains_any", [""]),
]


@pytest.mark.parametrize("op,value", LEAVES_ON_MISSING)
def test_missing_fact_makes_leaf_false(op, value):
    assert L(op, MISSING, value) is False


@pytest.mark.parametrize("op,value", LEAVES_ON_MISSING)
def test_not_around_missing_leaf_is_true(op, value):
    assert ev({"not": {"fact": "x", "op": op, "value": value}}, {}) is True


def test_undefined_keyword_reads_missing():
    # get() returns MISSING for an undefined keyword; nothing raises
    assert ev({"fact": "f.risk_score", "op": "gte", "value": 1}, {}) is False
    assert ev({"not": {"fact": "f.risk_score", "op": "gte", "value": 1}}, {}) is True


# ---------------------------------------------------------------- composition
def test_empty_all_true_empty_any_false():
    assert ev({"all": []}, {}) is True
    assert ev({"any": []}, {}) is False
    assert ev({"not": {"all": []}}, {}) is False
    assert ev({"not": {"any": []}}, {}) is True


def test_all_any_not_nesting():
    facts = {"a": 5, "b": "Dhaka", "c": True}
    t = {"fact": "a", "op": "gte", "value": 5}
    f = {"fact": "b", "op": "eq", "value": "dhaka"}
    assert ev({"all": [t, {"fact": "c", "op": "eq", "value": True}]}, facts) is True
    assert ev({"all": [t, f]}, facts) is False
    assert ev({"any": [f, t]}, facts) is True
    assert ev({"any": [f, f]}, facts) is False
    assert ev({"not": f}, facts) is True
    deep = {"all": [{"any": [f, {"not": {"all": [f, t]}}]},
                    {"not": {"any": [f, {"fact": "zz", "op": "eq", "value": 1}]}},
                    {"any": [{"not": {"not": t}}]}]}
    assert ev(deep, facts) is True


def test_eval_returns_plain_bool_and_does_not_raise_on_odd_types():
    facts = {"s": "abc", "n": 7, "b": True}
    for fact in ("s", "n", "b", "missing"):
        for op, value in [("eq", 7), ("gt", 1), ("in", ["abc", 7]), ("contains_any", ["a"]),
                          ("neq", "abc"), ("not_in", [True]), ("is_missing", None)]:
            r = ev({"fact": fact, "op": op, "value": value}, facts)
            assert r is True or r is False


# ---------------------------------------------------------------- select_rules
def R(rid, priority, when=None, stop=False, enabled=True, decision="HOLD"):
    return {"id": rid, "priority": priority, "enabled": enabled,
            "when": when if when is not None else {"all": []},
            "then": {"decision": decision, "reason": "NONE", "freeze": False},
            "stop": stop}


def ids(rules, facts=None):
    facts = facts or {}
    return [r["id"] for r in select_rules(rules, lambda n: facts.get(n, MISSING))]


def test_priority_ascending():
    rules = [R("A", 30), R("B", 10), R("C", 20), R("D", -5)]
    assert ids(rules) == ["D", "B", "C", "A"]


def test_tie_broken_by_id_codepoint():
    rules = [R("R-9", 10), R("R-10", 10), R("R-1", 10), R("r-0", 10), R("R-A", 10)]
    # codepoint order: "R-1" < "R-10" < "R-9" < "R-A" < "r-0"
    assert ids(rules) == ["R-1", "R-10", "R-9", "R-A", "r-0"]


def test_order_independent_of_input_order():
    rules = [R(f"R-{i}", i % 3) for i in range(12)]
    expected = [r["id"] for r in sorted(rules, key=lambda r: (r["priority"], r["id"]))]
    for seed in range(5):
        shuffled = rules[:]
        random.Random(seed).shuffle(shuffled)
        assert ids(shuffled) == expected


def test_big_priorities():
    rules = [R("A", 2 ** 40), R("B", 2 ** 40 - 1), R("C", -(2 ** 40))]
    assert ids(rules) == ["C", "B", "A"]


def test_disabled_rules_skipped_even_if_stop():
    rules = [R("A", 1, stop=True, enabled=False), R("B", 2), R("C", 3, enabled=False)]
    assert ids(rules) == ["B"]


def test_non_matching_rules_not_returned():
    never = {"any": []}
    assert ids([R("A", 1, when=never), R("B", 2)]) == ["B"]
    assert ids([R("A", 1, when=never)]) == []


def test_stop_only_when_stop_rule_matches():
    never = {"any": []}
    rules = [R("A", 1, when=never, stop=True), R("B", 2), R("C", 3, stop=True), R("D", 4)]
    assert ids(rules) == ["B", "C"]


def test_stop_first_rule_returns_only_it():
    rules = [R("Z", 0, stop=True), R("A", 5), R("B", 6)]
    assert ids(rules) == ["Z"]


def test_stop_respects_sorted_order_not_list_order():
    # "R-10" sorts before "R-9": the stop on R-10 hides R-9
    rules = [R("R-9", 10), R("R-10", 10, stop=True)]
    assert ids(rules) == ["R-10"]


def test_select_rules_uses_facts():
    big = {"fact": "event.amount", "op": "gte", "value": 50000}
    rules = [R("A", 1, when=big, stop=True), R("B", 2)]
    assert ids(rules, {"event.amount": 50000}) == ["A"]
    assert ids(rules, {"event.amount": 49999}) == ["B"]
    assert ids(rules, {}) == ["B"]
