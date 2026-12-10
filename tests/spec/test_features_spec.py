"""Rule Language §1.6 and §2 (Features): every row of the keyword table.

compute_feature(name, history, event): history holds earlier events in seq order,
never the current event. Values: int / str, or None when missing."""
from datetime import datetime, timedelta

import pytest

from app.features import compute_feature

BASE = datetime.fromisoformat("2026-12-11T01:00:00+06:00")  # windows cross midnight


def ts_before(seconds):
    return (BASE - timedelta(seconds=seconds)).isoformat()


NOW = BASE.isoformat()
assert NOW == "2026-12-11T01:00:00+06:00"

OUT4 = ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"]
MONEY = OUT4 + ["SALARY_CREDIT", "REMITTANCE_IN"]
ALL_TYPES = MONEY + ["LOGIN", "DEVICE_CHANGE", "SIM_SWAP", "PASSWORD_RESET",
                     "BENEFICIARY_ADD", "ANALYST_VERDICT", "RULES_UPDATE"]

KEY_PATH = {"account": "account_id", "customer": "customer.id", "card": "card_id",
            "device": "device_id", "payee": "counterparty.account_id"}


def set_path(e, path, value):
    parts = path.split(".")
    cur = e
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def get_path(e, path):
    cur = e
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def mk(typ, seq, ts, key=None, keyval=None, **fields):
    e = {"type": typ, "seq": seq, "ts": ts}
    if typ in MONEY:
        e["amount"] = 500
    if typ == "TRANSFER":
        e.setdefault("counterparty", {})["first_seen"] = None
    if key:
        set_path(e, KEY_PATH[key], keyval)
    for path, v in fields.items():
        set_path(e, path.replace("__", "."), v)
    return e


def cf(name, history, event):
    return compute_feature(name, list(history), event)


# ---------------------------------------------------------------------------
# Specification of each windowed feature, transcribed from the keyword table.
#   agg: count | sum | max | distinct ; cur: current event also counts
#   qual: fields that make an event pass the filter; bad: fields that fail it
#   val: counted value path for distinct
S = {}


def spec(name, W, key, types, agg, cur=False, qual=None, bad=None, val=None):
    S[name] = dict(W=W, key=key, types=types, agg=agg, cur=cur,
                   qual=qual or {}, bad=bad or [], val=val)


spec("f.agents_90m", 90, "account", ["MFS_CASHOUT"], "distinct", cur=True, val="agent_id")
spec("f.bills_20m", 20, "account", ["BILL_PAY"], "count")
spec("f.card_30m", 30, "card", ["CARD_TXN"], "count")
spec("f.card_cnt_5m", 5, "card", ["CARD_TXN"], "count")
spec("f.card_count_10m", 10, "card", ["CARD_TXN"], "count")
spec("f.card_max_120m", 120, "card", ["CARD_TXN"], "max", cur=True)
spec("f.card_max_30m", 30, "card", ["CARD_TXN"], "max")
spec("f.card_txn_15m", 15, "card", ["CARD_TXN"], "count")
spec("f.cash_count_60m", 60, "customer", ["MFS_CASHOUT"], "count")
spec("f.cash_max_45m", 45, "account", ["MFS_CASHOUT"], "max")
spec("f.cashouts_10m", 10, "account", ["MFS_CASHOUT"], "count")
spec("f.cp_senders_30m", 30, "payee", ["TRANSFER"], "distinct", cur=True, val="account_id")
spec("f.cust_amt_60m", 60, "customer", ["TRANSFER", "LOGIN"], "sum")
spec("f.dev_big_60m", 60, "device", ["TRANSFER", "MFS_CASHOUT"], "count",
     qual={"amount": 10000}, bad=[{"amount": 9999}])
spec("f.dev_fail_30m", 30, "device", ["LOGIN"], "count",
     qual={"success": False}, bad=[{"success": True}, {"success": 0}, {"success": "false"}])
spec("f.dev_people_60m", 60, "device", ["LOGIN", "TRANSFER"], "distinct", val="customer.id")
spec("f.devices_60m", 60, "customer", ["LOGIN"], "distinct", val="device_id")
spec("f.failed_25m", 25, "customer", ["LOGIN"], "count",
     qual={"success": False}, bad=[{"success": True}, {"success": 0}])
for _n in (20, 30, 45, 60):
    spec(f"f.failed_logins_{_n}m", _n, "customer", ["LOGIN"], "count",
         qual={"success": False}, bad=[{"success": True}, {"success": 0}])
spec("f.out_cnt_60m", 60, "account", OUT4, "count")
for _n in (10, 15, 20, 25, 30):
    spec(f"f.out_count_{_n}m", _n, "account", OUT4, "count")
spec("f.out_new_sum_90m", 90, "account", ["TRANSFER"], "sum",
     qual={"counterparty.first_seen": None}, bad=[{"counterparty.first_seen": "2026-11-01"}])
spec("f.out_sum_30m_inc", 30, "account", OUT4, "sum", cur=True)
for _n in (15, 30, 60, 90):
    spec(f"f.out_sum_{_n}m", _n, "account", OUT4, "sum")
spec("f.payers_60m", 60, "payee", ["TRANSFER"], "distinct", val="account_id")
spec("f.senders_15m", 15, "payee", ["TRANSFER"], "distinct", cur=True, val="account_id")
spec("f.senders_to_cp_60m", 60, "payee", ["TRANSFER"], "distinct", cur=True, val="account_id")
spec("f.small_card_10m", 10, "card", ["CARD_TXN"], "count",
     qual={"amount": 100}, bad=[{"amount": 101}])
spec("f.tr_max_60m", 60, "account", ["TRANSFER"], "max")

WINDOWED = sorted(S)


def _qualifying(s, seq, ts, keyval="K-1", amount=None, value="V-hist", typ=None):
    typ = typ or s["types"][0]
    fields = {k.replace(".", "__"): v for k, v in s["qual"].items()}
    e = mk(typ, seq, ts, s["key"], keyval, **fields)
    if amount is not None and typ != "LOGIN":
        e["amount"] = amount
    if s["agg"] == "sum" and typ == "LOGIN":
        e.pop("amount", None)
    if s["val"] and s["val"] != KEY_PATH[s["key"]]:
        set_path(e, s["val"], value)
    return e


def _amount_for(s, default):
    return s["qual"].get("amount", default)


def _current(s, seq=50, keyval="K-1"):
    """A current event of the feature's first type, sharing the key."""
    return _qualifying(s, seq, NOW, keyval, amount=_amount_for(s, 333), value="V-cur")


def _expected(s, included, current):
    evs = list(included)
    if s["cur"]:
        evs.append(current)
    if s["agg"] == "count":
        return len(evs)
    if s["agg"] == "sum":
        return sum(e["amount"] for e in evs if "amount" in e)
    if s["agg"] == "max":
        amts = [e["amount"] for e in evs if "amount" in e]
        return max(amts) if amts else None
    if s["agg"] == "distinct":
        return len({(type(get_path(e, s["val"])).__name__, get_path(e, s["val"])) for e in evs})
    raise AssertionError


def test_every_windowed_feature_of_the_table_is_specified():
    assert len(WINDOWED) == 39


@pytest.mark.parametrize("name", WINDOWED)
def test_empty_history(name):
    s = S[name]
    cur = _current(s)
    assert cf(name, [], cur) == _expected(s, [], cur)
    if s["agg"] in ("count", "sum", "distinct") and not s["cur"]:
        assert cf(name, [], cur) == 0
    if s["agg"] == "max" and not s["cur"]:
        assert cf(name, [], cur) is None


@pytest.mark.parametrize("name", WINDOWED)
def test_window_includes_exactly_W_minutes_before(name):
    s = S[name]
    h = _qualifying(s, 1, ts_before(s["W"] * 60), amount=_amount_for(s, 500))
    cur = _current(s)
    got = cf(name, [h], cur)
    assert got == _expected(s, [h], cur)
    assert got != _expected(s, [], cur) or s["agg"] == "max"


@pytest.mark.parametrize("name", WINDOWED)
def test_window_excludes_W_minutes_plus_one_second(name):
    s = S[name]
    h = _qualifying(s, 1, ts_before(s["W"] * 60 + 1), amount=_amount_for(s, 500))
    cur = _current(s)
    assert cf(name, [h], cur) == _expected(s, [], cur)


@pytest.mark.parametrize("name", WINDOWED)
def test_one_second_before_counts(name):
    s = S[name]
    h = _qualifying(s, 1, ts_before(1), amount=_amount_for(s, 500))
    cur = _current(s)
    assert cf(name, [h], cur) == _expected(s, [h], cur)


@pytest.mark.parametrize("name", WINDOWED)
def test_every_listed_type_counts(name):
    s = S[name]
    hist = [_qualifying(s, i + 1, ts_before(60 - i), amount=_amount_for(s, 1000 + i),
                        value=f"V-{i}", typ=t)
            for i, t in enumerate(s["types"])]
    cur = _current(s)
    assert cf(name, hist, cur) == _expected(s, hist, cur)


@pytest.mark.parametrize("name", WINDOWED)
def test_other_types_with_same_key_never_count(name):
    s = S[name]
    others = [t for t in ALL_TYPES if t not in s["types"]]
    hist = []
    for i, t in enumerate(others):
        e = mk(t, i + 1, ts_before(60 - i), s["key"], "K-1",
               **{k.replace(".", "__"): v for k, v in s["qual"].items()})
        if s["val"] and s["val"] != KEY_PATH[s["key"]]:
            set_path(e, s["val"], f"V-{i}")
        hist.append(e)
    cur = _current(s)
    assert cf(name, hist, cur) == _expected(s, [], cur)


@pytest.mark.parametrize("name", WINDOWED)
def test_different_key_never_counts(name):
    s = S[name]
    h = _qualifying(s, 1, ts_before(30), keyval="K-OTHER")
    cur = _current(s)
    assert cf(name, [h], cur) == _expected(s, [], cur)


@pytest.mark.parametrize("name", WINDOWED)
def test_past_event_without_key_never_counts(name):
    s = S[name]
    h = _qualifying(s, 1, ts_before(30))
    path = KEY_PATH[s["key"]].split(".")
    if len(path) == 1:
        del h[path[0]]
    else:
        del h[path[0]][path[1]]
    cur = _current(s)
    assert cf(name, [h], cur) == _expected(s, [], cur)


@pytest.mark.parametrize("name", WINDOWED)
def test_current_without_key_is_missing(name):
    s = S[name]
    h = _qualifying(s, 1, ts_before(30))
    cur = _current(s)
    path = KEY_PATH[s["key"]].split(".")
    if len(path) == 1:
        del cur[path[0]]
    else:
        del cur[path[0]][path[1]]
    assert cf(name, [h], cur) is None


@pytest.mark.parametrize("name,bad", [(n, b) for n in WINDOWED for b in S[n]["bad"]])
def test_filter(name, bad):
    s = S[name]
    good = _qualifying(s, 1, ts_before(20), amount=_amount_for(s, 500))
    fail = _qualifying(s, 2, ts_before(10))
    for path, v in bad.items():
        set_path(fail, path, v)
    cur = _current(s)
    assert cf(name, [good, fail], cur) == _expected(s, [good], cur)


@pytest.mark.parametrize("name", [n for n in WINDOWED if S[n]["agg"] == "count"])
def test_counts_several(name):
    s = S[name]
    hist = [_qualifying(s, i + 1, ts_before(s["W"] * 60 - i * 10)) for i in range(4)]
    hist.insert(0, _qualifying(s, 0, ts_before(s["W"] * 60 + 120)))  # outside
    assert cf(name, hist, _current(s)) == 4


@pytest.mark.parametrize("name", [n for n in WINDOWED if S[n]["agg"] == "count"])
def test_current_event_does_not_count_for_counts(name):
    s = S[name]
    # the current event qualifies itself but "does not count"
    assert cf(name, [], _current(s)) == 0


# ---------------------------------------------------------------- specific rows
def test_out_sum_30m_inc_includes_current_and_big_numbers():
    a = mk("TRANSFER", 1, ts_before(600), "account", "A-1", amount=3_000_000_000)
    b = mk("BILL_PAY", 2, ts_before(300), "account", "A-1", amount=3_000_000_000)
    cur = mk("CARD_TXN", 3, NOW, "account", "A-1", amount=7)
    assert cf("f.out_sum_30m_inc", [a, b], cur) == 6_000_000_007
    assert cf("f.out_sum_30m", [a, b], cur) == 6_000_000_000
    assert cf("f.out_sum_30m_inc", [], cur) == 7


def test_out_sum_ignores_money_in():
    hist = [mk("SALARY_CREDIT", 1, ts_before(60 * 60), "account", "A-1", amount=90000),
            mk("REMITTANCE_IN", 2, ts_before(30 * 60), "account", "A-1", amount=5000),
            mk("MFS_CASHOUT", 3, ts_before(20 * 60), "account", "A-1", amount=2000)]
    cur = mk("TRANSFER", 4, NOW, "account", "A-1", amount=10)
    assert cf("f.out_sum_60m", hist, cur) == 2000
    assert cf("f.out_count_10m", hist, cur) == 0
    assert cf("f.out_cnt_60m", hist, cur) == 1


def test_cust_amt_60m_skips_logins_without_amount():
    hist = [mk("LOGIN", 1, ts_before(50), "customer", "C-1", success=True),
            mk("TRANSFER", 2, ts_before(40), "customer", "C-1", amount=1200),
            mk("MFS_CASHOUT", 3, ts_before(30), "customer", "C-1", amount=999),
            mk("TRANSFER", 4, ts_before(20), "customer", "C-2", amount=5)]
    cur = mk("TRANSFER", 5, NOW, "customer", "C-1", amount=77)
    assert cf("f.cust_amt_60m", hist, cur) == 1200
    only_logins = [mk("LOGIN", 1, ts_before(5), "customer", "C-1", success=False)]
    assert cf("f.cust_amt_60m", only_logins, cur) == 0


def test_out_new_sum_90m_first_seen_missing_or_null():
    h1 = mk("TRANSFER", 1, ts_before(80 * 60), "account", "A-1", amount=100)
    h2 = mk("TRANSFER", 2, ts_before(70 * 60), "account", "A-1", amount=20)
    del h2["counterparty"]["first_seen"]                    # missing counts too
    h3 = mk("TRANSFER", 3, ts_before(60 * 60), "account", "A-1", amount=3,
            counterparty__first_seen="2026-12-01")         # known payee: no
    cur = mk("TRANSFER", 4, NOW, "account", "A-1", amount=1)
    assert cf("f.out_new_sum_90m", [h1, h2, h3], cur) == 120


def test_dev_big_60m_threshold_and_cashout_without_device():
    hist = [mk("TRANSFER", 1, ts_before(600), "device", "D-1", amount=10000),
            mk("TRANSFER", 2, ts_before(500), "device", "D-1", amount=9999),
            mk("MFS_CASHOUT", 3, ts_before(400), "account", "A-1", amount=50000),  # no device_id
            mk("MFS_CASHOUT", 4, ts_before(300), "device", "D-1", amount=10001)]
    cur = mk("TRANSFER", 5, NOW, "device", "D-1", amount=99999)
    assert cf("f.dev_big_60m", hist, cur) == 2
    assert cf("f.dev_big_60m", hist, mk("LOGIN", 5, NOW, "device", "D-1", success=True)) == 2
    assert cf("f.dev_big_60m", hist, mk("MFS_CASHOUT", 5, NOW, "account", "A-1")) is None


@pytest.mark.parametrize("name", ["f.small_card_10m"])
def test_small_card_threshold(name):
    hist = [mk("CARD_TXN", i + 1, ts_before(300 - i), "card", "K-1", amount=a)
            for i, a in enumerate([1, 100, 101, 5000])]
    assert cf(name, hist, mk("CARD_TXN", 9, NOW, "card", "K-1", amount=50)) == 2


def test_card_max_120m_current_counts_card_max_30m_not():
    h = mk("CARD_TXN", 1, ts_before(20 * 60), "card", "K-1", amount=400)
    cur = mk("CARD_TXN", 2, NOW, "card", "K-1", amount=900)
    assert cf("f.card_max_120m", [h], cur) == 900
    assert cf("f.card_max_30m", [h], cur) == 400
    assert cf("f.card_max_120m", [], cur) == 900
    assert cf("f.card_max_30m", [], cur) is None


def test_max_features_missing_when_none():
    cur_acc = mk("TRANSFER", 3, NOW, "account", "A-1", amount=1)
    assert cf("f.tr_max_60m", [], cur_acc) is None
    assert cf("f.cash_max_45m", [], cur_acc) is None
    hist = [mk("TRANSFER", 1, ts_before(60), "account", "A-1", amount=7),
            mk("MFS_CASHOUT", 2, ts_before(50), "account", "A-1", amount=3_000_000_001)]
    assert cf("f.tr_max_60m", hist, cur_acc) == 7
    assert cf("f.cash_max_45m", hist, cur_acc) == 3_000_000_001


def test_distinct_values_of_different_types_differ():
    hist = [mk("MFS_CASHOUT", i + 1, ts_before(100 + i), "account", "A-1", agent_id=v)
            for i, v in enumerate([1, True, "1", "AG-1", "AG-1"])]
    cur = mk("TRANSFER", 9, NOW, "account", "A-1")  # does not qualify itself
    assert cf("f.agents_90m", hist, cur) == 4


def test_agents_90m_current_cashout_counts():
    hist = [mk("MFS_CASHOUT", 1, ts_before(60), "account", "A-1", agent_id="AG-1"),
            mk("MFS_CASHOUT", 2, ts_before(30), "account", "A-1", agent_id="AG-2")]
    assert cf("f.agents_90m", hist, mk("MFS_CASHOUT", 3, NOW, "account", "A-1", agent_id="AG-3")) == 3
    assert cf("f.agents_90m", hist, mk("MFS_CASHOUT", 3, NOW, "account", "A-1", agent_id="AG-1")) == 2
    assert cf("f.agents_90m", [], mk("MFS_CASHOUT", 3, NOW, "account", "A-1", agent_id="AG-1")) == 1


@pytest.mark.parametrize("name,cur_counts", [("f.cp_senders_30m", True), ("f.senders_15m", True),
                                             ("f.senders_to_cp_60m", True), ("f.payers_60m", False)])
def test_payee_sender_counts(name, cur_counts):
    hist = [mk("TRANSFER", 1, ts_before(600), "payee", "X-1", account_id="A-1"),
            mk("TRANSFER", 2, ts_before(500), "payee", "X-1", account_id="A-2"),
            mk("TRANSFER", 3, ts_before(400), "payee", "X-1", account_id="A-1"),
            mk("TRANSFER", 4, ts_before(300), "payee", "X-2", account_id="A-7")]
    new_sender = mk("TRANSFER", 5, NOW, "payee", "X-1", account_id="A-3")
    old_sender = mk("TRANSFER", 5, NOW, "payee", "X-1", account_id="A-1")
    assert cf(name, hist, new_sender) == (3 if cur_counts else 2)
    assert cf(name, hist, old_sender) == 2
    assert cf(name, [], new_sender) == (1 if cur_counts else 0)


def test_dev_people_and_devices():
    hist = [mk("LOGIN", 1, ts_before(900), "device", "D-1", customer__id="C-1", success=True),
            mk("TRANSFER", 2, ts_before(800), "device", "D-1", customer__id="C-2"),
            mk("LOGIN", 3, ts_before(700), "device", "D-1", customer__id="C-1", success=False),
            mk("MFS_CASHOUT", 4, ts_before(600), "device", "D-1", customer__id="C-3"),
            mk("LOGIN", 5, ts_before(500), "device", "D-2", customer__id="C-1", success=True)]
    cur = mk("LOGIN", 6, NOW, "device", "D-1", customer__id="C-9", success=True)
    assert cf("f.dev_people_60m", hist, cur) == 2
    cur_c = mk("TRANSFER", 6, NOW, "customer", "C-1", device_id="D-5")
    assert cf("f.devices_60m", hist, cur_c) == 2


def test_failed_logins_variants_use_their_own_window():
    hist = [mk("LOGIN", 1, ts_before(59 * 60), "customer", "C-1", success=False),
            mk("LOGIN", 2, ts_before(44 * 60), "customer", "C-1", success=False),
            mk("LOGIN", 3, ts_before(29 * 60), "customer", "C-1", success=False),
            mk("LOGIN", 4, ts_before(24 * 60), "customer", "C-1", success=False),
            mk("LOGIN", 5, ts_before(19 * 60), "customer", "C-1", success=False),
            mk("LOGIN", 6, ts_before(60), "customer", "C-1", success=True)]
    cur = mk("TRANSFER", 7, NOW, "customer", "C-1")
    assert cf("f.failed_logins_20m", hist, cur) == 1
    assert cf("f.failed_25m", hist, cur) == 2
    assert cf("f.failed_logins_30m", hist, cur) == 3
    assert cf("f.failed_logins_45m", hist, cur) == 4
    assert cf("f.failed_logins_60m", hist, cur) == 5


def test_out_count_variants_use_their_own_window():
    hist = [mk(t, i + 1, ts_before(m * 60), "account", "A-1")
            for i, (t, m) in enumerate([("TRANSFER", 60), ("MFS_CASHOUT", 30), ("CARD_TXN", 25),
                                        ("BILL_PAY", 20), ("TRANSFER", 15), ("CARD_TXN", 10)])]
    cur = mk("TRANSFER", 9, NOW, "account", "A-1")
    assert [cf(f"f.out_count_{n}m", hist, cur) for n in (10, 15, 20, 25, 30)] == [1, 2, 3, 4, 5]
    assert cf("f.out_cnt_60m", hist, cur) == 6
    assert [cf(f"f.out_sum_{n}m", hist, cur) for n in (15, 30, 60, 90)] == [1000, 2500, 3000, 3000]


def test_account_features_missing_on_event_without_account():
    hist = [mk("TRANSFER", 1, ts_before(60), "account", "A-1")]
    lg = mk("LOGIN", 2, NOW, "customer", "C-1", success=False, device_id="D-1")
    for name in ("f.out_count_10m", "f.out_sum_60m", "f.mins_since_out", "f.last_memo",
                 "f.bills_20m", "f.tr_max_60m"):
        assert cf(name, hist, lg) is None, name


# ---------------------------------------------------------------- "minutes since"
SINCE = {
    "f.mins_since_device_change": ("customer", "DEVICE_CHANGE", {}),
    "f.mins_since_fail": ("customer", "LOGIN", {"success": False}),
    "f.mins_since_login": ("customer", "LOGIN", {"success": True}),
    "f.mins_since_out": ("account", None, {}),
    "f.mins_since_reset": ("customer", "PASSWORD_RESET", {}),
    "f.mins_since_sim_swap": ("customer", "SIM_SWAP", {}),
}


def _since_event(name, seq, ts, keyval="K-1", typ=None):
    key, t, f = SINCE[name]
    return mk(typ or t or "TRANSFER", seq, ts, key, keyval, **f)


@pytest.mark.parametrize("name", sorted(SINCE))
@pytest.mark.parametrize("secs,expected", [(0 + 1, 0), (59, 0), (60, 60 // 60), (119, 1),
                                           (3599, 59), (3600, 60), (10 * 3600 + 59, 600)])
def test_minutes_since_rounded_down(name, secs, expected):
    h = _since_event(name, 1, ts_before(secs))
    cur = mk("TRANSFER", 2, NOW, SINCE[name][0], "K-1")
    assert cf(name, [h], cur) == expected


@pytest.mark.parametrize("name", sorted(SINCE))
def test_minutes_since_latest_and_missing(name):
    key = SINCE[name][0]
    cur = mk("TRANSFER", 9, NOW, key, "K-1")
    assert cf(name, [], cur) is None
    hist = [_since_event(name, 1, ts_before(5000)), _since_event(name, 2, ts_before(700)),
            _since_event(name, 3, ts_before(100), keyval="K-2")]
    assert cf(name, hist, cur) == 11
    cur_nokey = mk("TRANSFER", 9, NOW)
    cur_nokey.pop("account_id", None)
    assert cf(name, hist, cur_nokey) is None


def test_mins_since_out_every_outgoing_type():
    for t in OUT4:
        h = mk(t, 1, ts_before(185), "account", "A-1")
        assert cf("f.mins_since_out", [h], mk("TRANSFER", 2, NOW, "account", "A-1")) == 3, t
    for t in ("SALARY_CREDIT", "REMITTANCE_IN"):
        h = mk(t, 1, ts_before(185), "account", "A-1")
        assert cf("f.mins_since_out", [h], mk("TRANSFER", 2, NOW, "account", "A-1")) is None, t


def test_mins_since_fail_and_login_filter_on_success():
    hist = [mk("LOGIN", 1, ts_before(30 * 60), "customer", "C-1", success=False),
            mk("LOGIN", 2, ts_before(10 * 60), "customer", "C-1", success=True),
            mk("LOGIN", 3, ts_before(5 * 60), "customer", "C-1", success=0)]
    cur = mk("TRANSFER", 4, NOW, "customer", "C-1")
    assert cf("f.mins_since_fail", hist, cur) == 30
    assert cf("f.mins_since_login", hist, cur) == 10


def test_since_and_latest_have_no_window():
    h = mk("SIM_SWAP", 1, "2026-12-10T02:00:00+06:00", "customer", "C-1")
    assert cf("f.mins_since_sim_swap", [h], mk("TRANSFER", 2, NOW, "customer", "C-1")) == 23 * 60


# ---------------------------------------------------------------- "latest earlier"
def test_last_memo():
    cur = mk("TRANSFER", 9, NOW, "account", "A-1")
    assert cf("f.last_memo", [], cur) is None
    h1 = mk("TRANSFER", 1, ts_before(900), "account", "A-1", memo="first")
    h2 = mk("TRANSFER", 2, ts_before(800), "account", "A-1", memo="Invest BONUS")
    h3 = mk("MFS_CASHOUT", 3, ts_before(700), "account", "A-1", memo="cash")
    h4 = mk("TRANSFER", 4, ts_before(600), "account", "A-2", memo="other account")
    assert cf("f.last_memo", [h1, h2, h3, h4], cur) == "Invest BONUS"
    assert cf("f.last_out_memo", [h1, h2, h3, h4], cur) == "cash"


def test_last_memo_latest_without_memo_is_missing():
    cur = mk("TRANSFER", 9, NOW, "account", "A-1")
    h1 = mk("TRANSFER", 1, ts_before(900), "account", "A-1", memo="had one")
    h2 = mk("TRANSFER", 2, ts_before(800), "account", "A-1")             # memo absent
    h3 = mk("TRANSFER", 2, ts_before(800), "account", "A-1", memo=None)  # memo null
    h4 = mk("TRANSFER", 2, ts_before(800), "account", "A-1", memo="")    # empty is present
    assert cf("f.last_memo", [h1, h2], cur) is None
    assert cf("f.last_memo", [h1, h3], cur) is None
    assert cf("f.last_memo", [h1, h4], cur) == ""
    assert cf("f.last_out_memo", [h1, h2], cur) is None
    c = mk("MFS_CASHOUT", 3, ts_before(100), "account", "A-1")           # no memo
    assert cf("f.last_out_memo", [h1, c], cur) is None
    assert cf("f.last_memo", [h1, c], cur) == "had one"


def test_last_reset_method_and_new_device():
    cur = mk("TRANSFER", 9, NOW, "customer", "C-1")
    assert cf("f.last_reset_method", [], cur) is None
    assert cf("f.new_device", [], cur) is None
    hist = [mk("PASSWORD_RESET", 1, ts_before(900), "customer", "C-1", method="SMS_OTP"),
            mk("PASSWORD_RESET", 2, ts_before(800), "customer", "C-1", method="CALL_CENTER"),
            mk("PASSWORD_RESET", 3, ts_before(700), "customer", "C-2", method="EMAIL"),
            mk("DEVICE_CHANGE", 4, ts_before(600), "customer", "C-1",
               old_device_id="D-1", new_device_id="D-2"),
            mk("DEVICE_CHANGE", 5, ts_before(500), "customer", "C-1",
               old_device_id="D-2", new_device_id="D-3"),
            mk("DEVICE_CHANGE", 6, ts_before(400), "customer", "C-3",
               old_device_id="D-8", new_device_id="D-9")]
    assert cf("f.last_reset_method", hist, cur) == "CALL_CENTER"
    assert cf("f.new_device", hist, cur) == "D-3"
    tail = [mk("PASSWORD_RESET", 7, ts_before(100), "customer", "C-1"),
            mk("DEVICE_CHANGE", 8, ts_before(50), "customer", "C-1", old_device_id="D-3")]
    assert cf("f.last_reset_method", hist + tail, cur) is None
    assert cf("f.new_device", hist + tail, cur) is None


def test_latest_features_missing_without_current_key():
    hist = [mk("PASSWORD_RESET", 1, ts_before(900), "customer", "C-1", method="SMS_OTP")]
    cur = mk("TRANSFER", 9, NOW, "account", "A-1")  # no customer block
    assert cf("f.last_reset_method", hist, cur) is None


# ---------------------------------------------------------------- undefined names
@pytest.mark.parametrize("name", [
    "f.failed_logins_15m", "f.failed_logins_25m", "f.out_count_60m", "f.out_count_5m",
    "f.out_cnt_10m", "f.out_sum_45m", "f.out_sum_20m", "f.card_max_60m", "f.senders_30m",
    "f.agents_60m", "f.risk_score", "f.mins_since_beneficiary_add", "out_count_10m",
    "f.OUT_COUNT_10M", "", "f.",
])
def test_undefined_features_are_missing(name):
    hist = [mk(t, i + 1, ts_before(100 - i), "account", "A-1",
               customer__id="C-1", card_id="K-1", device_id="D-1", success=False)
            for i, t in enumerate(OUT4 + ["LOGIN"])]
    cur = mk("TRANSFER", 9, NOW, "account", "A-1", customer__id="C-1", device_id="D-1")
    assert cf(name, hist, cur) is None
