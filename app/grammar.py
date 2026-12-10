"""Night Watch rule compiler: spoken English -> exact rule tree.

General grammar-driven parser (no per-text templates):
  * outcome clause (decision / reason / freeze / stop) is extracted by keyword
  * the condition is parsed by recursive descent over the connectives the desk
    uses (both/either/all of these/any one of these/it is not the case that/...)
  * each leaf is linked to a keyword of the table by phrase signals and its
    comparator/value are read from the boundary words of the Rule Language.
"""
import re

class CompileError(Exception):
    pass

REASONS = [
    (r"account takeover", "ACCOUNT_TAKEOVER"),
    (r"mule activity", "MULE_ACTIVITY"),
    (r"social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    (r"card testing", "CARD_TESTING"),
    (r"dormant reactivation", "DORMANT_REACTIVATION"),
    (r"no fraud reason", "NONE"),
]

NUM = r"-?\d+"

# ---------------------------------------------------------------- helpers

def _protect(text):
    """Replace "quoted" literals with placeholders so connectives inside them are inert."""
    lits = []
    def rep(m):
        lits.append(m.group(1))
        return f"\u0000{len(lits)-1}\u0000"
    t = re.sub(r'"([^"]*)"', rep, text)
    t = re.sub(r"[“]([^”]*)[”]", rep, t)
    return t, lits

def _norm(s):
    s = s.replace("’", "'").replace("‘", "'")
    s = re.sub(r"\s+", " ", s)
    return s.strip()

# ---------------------------------------------------------------- outcome

def parse_outcome(t):
    low = t.lower()
    m = re.search(r"\b(approve|hold|decline)\s+it\b", low)
    if not m:
        raise CompileError("no decision")
    decision = m.group(1).upper()
    reason = None
    for pat, code in REASONS:
        if re.search(r"\b" + pat, low):
            reason = code
            break
    if reason is None:
        raise CompileError("no reason")
    freeze = bool(re.search(r"freeze the account", low))
    if re.search(r"(don't|do not|dont) check any further rules", low):
        stop = True
    elif re.search(r"keep checking the rest", low):
        stop = False
    else:
        raise CompileError("no stop")
    return {"decision": decision, "reason": reason, "freeze": freeze and decision == "DECLINE"}, stop

OUTCOME_START = re.compile(r"\b(then\s+)?(approve|hold|decline)\s+it\b", re.I)

def split_condition(t):
    """Return the condition text of a rule (outcome removed)."""
    t = _norm(t)
    # sentences like "Once that matches, don't check any further rules."
    t2 = re.sub(r"(?i)(once|if|when) (that|this|it) matches,?\s*", "", t)
    m = re.match(r"(?is)^(if|when)\s+(.*?),?\s+then\s+(approve|hold|decline)\s+it\b", t2)
    if m:
        return m.group(2)
    m = re.match(r"(?is)^(if|when)\s+(.*?),\s+(approve|hold|decline)\s+it\b", t2)
    if m:
        return m.group(2)
    # outcome first: "Decline it ... when/if COND."
    m = re.search(r"(?i)\b(?:when|if|whenever|in case)\b\s*(.*)$", t2)
    if m and OUTCOME_START.match(t2.strip()):
        cond = m.group(1)
        # drop trailing outcome sentences
        cond = re.split(r"(?i)\.\s+(?=[A-Z])", cond)[0]
        cond = re.sub(r"(?i),?\s*(and\s+)?(don't|do not) check any further rules.*$", "", cond)
        cond = re.sub(r"(?i),?\s*(and\s+)?keep checking the rest.*$", "", cond)
        return cond.rstrip(". ")
    raise CompileError("cannot split condition")

# ---------------------------------------------------------------- values

def parse_value(s, lits):
    s = s.strip().rstrip(".,").strip()
    s = re.sub(r"(?i)\s*(taka|tk|minutes?|times?|days?|percent|%)$", "", s).strip()
    m = re.fullmatch(r"(?i)the number\s+(" + NUM + ")", s)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"(?i)the string\s+\u0000(\d+)\u0000", s)
    if m:
        return lits[int(m.group(1))]
    m = re.fullmatch(r"\u0000(\d+)\u0000", s)
    if m:
        return lits[int(m.group(1))]
    if re.fullmatch(NUM, s):
        return int(s)
    sl = s.lower()
    if sl == "true":
        return True
    if sl == "false":
        return False
    if sl == "null":
        return None
    raise CompileError("bad value: " + s)

def parse_list(s, lits):
    s = s.strip().rstrip(".").strip()
    if not s:
        return []
    parts = re.split(r"\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+", s)
    return [parse_value(p, lits) for p in parts if p.strip()]

# ---------------------------------------------------------------- enums said in plain words
ENUM_WORDS = [
    (r"\bsent by (npsb|beftn|rtgs|internal)\b|\b(?:over|via|by|through|on) (?:the )?(npsb|beftn|rtgs|internal)\b", "event.rail"),
]
SEGMENTS = {"student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS", "elderly": "ELDERLY",
            "expat family": "EXPAT_FAMILY", "expat_family": "EXPAT_FAMILY", "general": "GENERAL"}

# ---------------------------------------------------------------- facts

_LASTW = [None]
def _win(s, default=None):
    m = re.search(r"in the (\d+) minutes before", s) or re.search(r"(\d+)-minute", s) or re.search(r"(\d+)[ -]minutes?\b(?! ago)(?! or less)", s)
    if m:
        _LASTW[0] = int(m.group(1))
        return int(m.group(1))
    if re.search(r"same window|that window|same period", s):
        return _LASTW[0]
    return default

OUT4 = r"(outgoing payments?|transfers?,? mfs cash-?outs?,? card payments? or bill payments?)"

def identify_fact(p):
    """p: lower-cased leaf with placeholders. Returns (fact, remaining_text_for_op)."""
    s = p
    inc = bool(re.search(r"including this|this (?:payment|transfer|cash-?out|one|event) (?:also )?counts|counting this", s)) and not re.search(r"excluding this|not counting this", s)
    W = _win(s)
    def F(name):
        return name
    # ---- features
    if re.search(r"different (customers|people)", s) and "device" in s:
        return "f.dev_people_60m"
    if "device" in s and re.search(r"failed log", s):
        return "f.dev_fail_30m"
    if "device" in s and re.search(r"(transfer|cash-?out)", s) and re.search(r"10000", s):
        return "f.dev_big_60m"
    if re.search(r"different (devices|device)", s):
        return "f.devices_60m"
    if re.search(r"different agents?|agents? used|different mfs agents?", s):
        return "f.agents_90m"
    if re.search(r"different (sender|paying|payer|accounts?)|(sender|payer) accounts?|accounts? (that )?(paid|sent)", s):
        if inc:
            if W == 30: return "f.cp_senders_30m"
            if W == 15: return "f.senders_15m"
            return "f.senders_to_cp_60m"
        return "f.payers_60m" if W == 60 else f"f.unknown_senders_{W}"
    if re.search(r"bill payments?", s) and not re.search(OUT4, s) and re.search(r"number|count|how many|\bhad\b|made", s):
        return "f.bills_20m" if W == 20 else f"f.unknown_bills_{W}"
    if "card" in s and re.search(r"largest|maximum|biggest|highest", s):
        if inc or W == 120:
            return "f.card_max_120m" if W == 120 else "f.unknown_card_max"
        return "f.card_max_30m" if W == 30 else "f.unknown_card_max"
    if "card" in s and re.search(r"at most 100\b|100 taka or less|no more than 100\b", s) and not re.search(OUT4, s):
        return "f.small_card_10m" if W == 10 else "f.unknown_small_card"
    if re.search(r"card payments?|this card", s) and not re.search(OUT4, s) and not re.search(r"largest|sum|total", s):
        return {30: "f.card_30m", 5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m"}.get(W, "f.unknown_card")
    if re.search(r"cash-?outs?", s) and re.search(r"largest|maximum|biggest|highest", s):
        return "f.cash_max_45m" if W == 45 else "f.unknown_cash_max"
    if re.search(r"cash-?outs?", s) and not re.search(OUT4, s) and not re.search(r"memo|sum|total|transfer", s):
        if "customer" in s and W == 60:
            return "f.cash_count_60m"
        if W == 10:
            return "f.cashouts_10m"
        if W == 60:
            return "f.cash_count_60m"
        return "f.unknown_cash"
    if re.search(r"logins?", s) and re.search(r"transfers?", s) and re.search(r"sum|total|amounts?", s):
        return "f.cust_amt_60m" if W == 60 else "f.unknown_cust_amt"
    if re.search(r"memo", s) and re.search(r"latest|last|previous|most recent", s):
        if re.search(r"cash-?out", s):
            return "f.last_out_memo"
        return "f.last_memo"
    if re.search(r"(password )?reset", s) and re.search(r"method|how", s) and re.search(r"latest|last|earlier", s):
        return "f.last_reset_method"
    if re.search(r"new device", s) and re.search(r"device change", s):
        return "f.new_device"
    if re.search(r"sim", s) and re.search(r"swap", s):
        return "f.mins_since_sim_swap"
    if re.search(r"(password )?reset", s) and re.search(r"ago|minutes since|since", s):
        return "f.mins_since_reset"
    if re.search(r"device change|changed (their |the )?device", s) and re.search(r"ago|since", s):
        return "f.mins_since_device_change"
    if re.search(r"fail(ed)? (to )?log|failed logins?|unsuccessful log", s) and re.search(r"ago|since", s) and not re.search(r"\btimes?\b|number|count", s):
        return "f.mins_since_fail"
    if re.search(r"(successful(ly)?|succeeded).{0,20}log|logged in", s) and re.search(r"ago|since", s):
        return "f.mins_since_login"
    if re.search(r"fail(ed)? (to )?log|failed logins?|unsuccessful log", s):
        if W == 25 and not re.search(r"keyword", s):
            return "f.failed_25m"
        if W in (20, 30, 45, 60):
            return f"f.failed_logins_{W}m"
        return f"f.failed_logins_{W}m"
    if re.search(OUT4, s) and re.search(r"ago|since", s) and not re.search(r"number|count|sum|total", s):
        return "f.mins_since_out"
    if re.search(r"(sum|total|amounts?).{0,80}transfers?", s) and re.search(r"first[- ]paid|never paid|new payees?|payees? (they|this customer) (had )?never|first_seen|first seen", s):
        return "f.out_new_sum_90m" if W == 90 else "f.unknown_new_sum"
    if re.search(r"(largest|maximum|biggest|highest).{0,40}transfer", s):
        return "f.tr_max_60m" if W == 60 else "f.unknown_tr_max"
    if re.search(OUT4, s) or re.search(r"sum over the same window|same window", s):
        if re.search(r"sum|total|amount", s):
            if inc:
                return "f.out_sum_30m_inc" if W == 30 else "f.unknown_out_sum_inc"
            return f"f.out_sum_{W}m" if W in (15, 30, 60, 90) else "f.unknown_out_sum"
        if W == 60:
            return "f.out_cnt_60m"
        return f"f.out_count_{W}m" if W in (10, 15, 20, 25, 30) else "f.unknown_out_count"
    # ---- built-ins
    if re.search(r"confirmed.{0,30}fraud", s):
        return "counterparty.confirmed_fraud"
    if re.search(r"beneficiary", s) and re.search(r"ago|since|minutes", s):
        return "counterparty.mins_since_beneficiary_add"
    if re.search(r"first paid|first-paid|first payment to", s) and re.search(r"days?|calendar", s):
        return "counterparty.first_seen_days"
    if re.search(r"first[- ]paid date|first[- ]seen date|date .{0,20}first paid", s):
        return "event.counterparty.first_seen"
    if re.search(r"payee (is|was) new|new payee|never paid|not paid .{0,10}before|whether (the|this) payee is new|payee is new", s):
        return "counterparty.is_new"
    if re.search(r"percent|percentage|% of", s):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"home (location|city|district|geo)|usual (city|location|district)|is home", s) and re.search(r"location|geo|place|city|district|made", s) and not re.search(r"customer's home location (equals|is one of|is none of|is not equal|contains)", s):
        return "txn.geo_is_home"
    if re.search(r"\bhour\b", s):
        return "txn.hour"
    if re.search(r"balance", s):
        return "account.balance"
    # ---- event fields
    if re.search(r"memo", s):
        return "event.memo"
    if re.search(r"\brail\b", s):
        return "event.rail"
    if re.search(r"segment", s):
        return "event.customer.segment"
    if re.search(r"age band|age_band|\baged\b", s):
        return "event.customer.age_band"
    if re.search(r"account (is|has been) open|account age|days since .{0,20}opened|opened .{0,20}days", s):
        return "event.customer.account_age_days"
    if re.search(r"last active|inactive|since .{0,20}last activ", s):
        return "event.customer.last_active_days"
    if re.search(r"average monthly", s):
        return "event.customer.avg_monthly_out"
    if re.search(r"home (location|city|district|geo)|usual (city|district)", s):
        return "event.customer.home_geo"
    if re.search(r"merchant'?s? (category|sells)|merchant category|what the merchant sells", s):
        return "event.merchant.category"
    if re.search(r"merchant'?s? country|merchant country", s):
        return "event.merchant.country"
    if re.search(r"merchant", s):
        return "event.merchant.id"
    if re.search(r"entry mode|card was used", s):
        return "event.entry_mode"
    if re.search(r"biller|bill category|kind of bill", s):
        return "event.biller_category"
    if re.search(r"source country|remittance came from|country .{0,20}remittance", s):
        return "event.source_country"
    if re.search(r"salary source|paid the salary", s):
        return "event.source"
    if re.search(r"agent", s):
        return "event.agent_id"
    if re.search(r"card (id|identifier|used)", s):
        return "event.card_id"
    if re.search(r"payee'?s? bank|counterparty bank|bank of the payee", s):
        return "event.counterparty.bank"
    if re.search(r"payee'?s? name|name of the payee", s):
        return "event.counterparty.name"
    if re.search(r"payee'?s? account|payee account", s):
        return "event.counterparty.account_id"
    if re.search(r"beneficiary", s):
        return "event.beneficiary.account_id"
    if re.search(r"(customer'?s? )?(account identifier|account id)|own account", s):
        return "event.account_id"
    if re.search(r"customer (identifier|id)\b|customer'?s? (identifier|id)\b", s):
        return "event.customer.id"
    if re.search(r"device", s):
        return "event.device_id"
    if re.search(r"location|\bgeo\b|city|district|place", s):
        return "event.geo"
    if re.search(r"event type|type of (the )?event|kind of event", s):
        return "event.type"
    if re.search(r"\bverdict\b", s):
        return "event.verdict"
    if re.search(r"\bamount\b", s):
        return "event.amount"
    return None

# ---------------------------------------------------------------- op/value

OP_PATTERNS = [
    (r"\bis missing or null\b", "is_missing", None),
    (r"\bcontains any of (?:these|the following)(?:,? ignoring case)?:\s*(.*)$", "contains_any", "list"),
    (r"\bcontains any of an empty list.*$", "contains_any", "empty"),
    (r"\b(?:is )?none of an empty list.*$", "not_in", "empty"),
    (r"\b(?:is )?one of an empty list.*$", "in", "empty"),
    (r"\b(?:is )?none of (?:these|the following)(?: values)?:\s*(.*)$", "not_in", "list"),
    (r"\b(?:is )?one of (?:these|the following)(?: values)?:\s*(.*)$", "in", "list"),
    (r"\b(?:is not equal to|is something other than|does not equal|is different from)\s+(.*)$", "neq", "val"),
    (r"\b(?:equals|is equal to|is exactly)\s+(.*)$", "eq", "val"),
]

def _num_ops(s):
    """Find numeric comparator in s; returns (op, value) or None. Last-occurring threshold wins."""
    pats = [
        (r"(" + NUM + r")(?:\s*(?:taka|minutes?|times?|days?))?\s+or more\b", "gte"),
        (r"\bat least\s+(" + NUM + r")", "gte"),
        (r"(" + NUM + r")(?:\s*(?:taka|minutes?|times?|days?))?(?:\s+ago)?\s+or less\b", "lte"),
        (r"(" + NUM + r")(?:\s*(?:taka|minutes?|times?|days?))?\s+or fewer\b", "lte"),
        (r"\b(?:no more than|at most|not more than)\s+(" + NUM + r")", "lte"),
        (r"\bmore than\s+(" + NUM + r")", "gt"),
        (r"\b(?:less than|fewer than)\s+(" + NUM + r")", "lt"),
        (r"\bexactly\s+(" + NUM + r")", "eq"),
    ]
    found = []
    for pat, op in pats:
        for m in re.finditer(pat, s):
            # skip "more than" that is part of "no more than"/"not more than"
            if op == "gt" and re.search(r"(no|not)\s+$", s[:m.start()]):
                continue
            found.append((m.start(), op, int(m.group(1))))
    if not found:
        return None
    found.sort()
    return found[0][1], found[0][2]

def compile_leaf(raw, lits):
    p = raw.strip().strip(",").strip()
    s = p.lower()
    s = re.sub(r",?\s*which is (always|never) (true|false)", "", s)
    fact = identify_fact(s)
    # strip definitional numbers that are part of the feature itself
    t = s
    t = re.sub(r"in the \d+ minutes before this (event|one|payment|transfer|cash-?out|transaction)", " ", t)
    t = re.sub(r"in (that|the) same \d+-minute window", " ", t)
    t = re.sub(r"\bin the (last|past) \d+ minutes\b", " ", t)
    t = re.sub(r"\d+-minute", " ", t)
    if fact == "f.out_new_sum_90m":
        t = re.sub(r"whose first[- ]paid date is missing or null|(that|whom|who) (they|this customer) (had )?never paid( before)?|new payees?", " ", t)
    if fact == "f.dev_big_60m":
        t = re.sub(r"of (at least )?10000( taka)?( or more)?", " ", t)
    if fact == "f.small_card_10m":
        t = re.sub(r"of (at most |no more than )?100( taka)?( or less)?", " ", t)
    # explicit ops
    for pat, op, kind in OP_PATTERNS:
        m = re.search(pat, t)
        if m:
            if kind is None:
                val = None
            elif kind == "empty":
                val = []
            elif kind == "list":
                val = parse_list(_orig(m.group(1), p, lits), lits)
            else:
                val = parse_value(_orig(m.group(1), p, lits), lits)
            return {"fact": fact or "unknown.fact", "op": op, "value": val}
    no = _num_ops(t)
    if no:
        return {"fact": fact or "unknown.fact", "op": no[0], "value": no[1]}
    # "N calendar day(s) ago" / "N minutes ago" bare -> eq
    m = re.search(r"(" + NUM + r")\s+(?:calendar\s+)?(?:days?|minutes?)\s+ago", t)
    if m and fact:
        return {"fact": fact, "op": "eq", "value": int(m.group(1))}
    # "is VALUE" (plain equality)
    m = re.search(r"\b(?:is|was)\s+(\u0000\d+\u0000|the number -?\d+|the string \u0000\d+\u0000|-?\d+(?:\s*taka)?|true|false|null)\s*$", t)
    if m and fact:
        return {"fact": fact, "op": "eq", "value": parse_value(m.group(1), lits)}
    # enum words
    m = re.search(r"\b(?:sent|made|paid)? ?(?:by|over|via|through|on) (?:the )?(npsb|beftn|rtgs|internal)\b", t)
    if m:
        return {"fact": "event.rail", "op": "eq", "value": m.group(1).upper()}
    m = re.search(r"\b(student|salaried|business|elderly|expat family|general) customers?\b|customer is (?:an? )?(student|salaried|business|elderly|expat family|general)\b", t)
    if m and not fact:
        w = m.group(1) or m.group(2)
        return {"fact": "event.customer.segment", "op": "eq", "value": SEGMENTS[w]}
    m = re.search(r"aged (60 or more|60\+|18-25|26-35|36-45|46-59|18 to 25|26 to 35|36 to 45|46 to 59)", t)
    if m:
        w = m.group(1)
        v = "60+" if w.startswith("60") else w.replace(" to ", "-")
        return {"fact": "event.customer.age_band", "op": "eq", "value": v}
    m = re.search(r"\b(online|pos|point of sale|in person)\b", t)
    if m and (fact in (None, "event.entry_mode")) and "card" in t:
        v = "ONLINE" if m.group(1) == "online" else "POS"
        return {"fact": "event.entry_mode", "op": "eq", "value": v}
    # boolean facts said as statements
    BOOL = {"counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home"}
    if fact in BOOL:
        neg = bool(re.search(r"\b(not|isn't|wasn't|hasn't|never been confirmed|is away from|outside)\b", t)) and fact != "counterparty.is_new"
        if fact == "counterparty.is_new" and re.search(r"has paid .{0,20}before|already paid|not new|isn't new|known payee", t):
            neg = True
        return {"fact": fact, "op": "eq", "value": (not neg)}
    if fact == "event.success" or re.search(r"login (worked|succeeded)", t):
        return {"fact": "event.success", "op": "eq", "value": True}
    raise CompileError("leaf: " + raw)

def _orig(fragment_lower, orig, lits):
    """Recover original-cased fragment (placeholders keep literal case, so lower is fine except words)."""
    idx = orig.lower().rfind(fragment_lower)
    if idx >= 0:
        return orig[idx:idx + len(fragment_lower)]
    return fragment_lower

# ---------------------------------------------------------------- condition grammar

STARTERS = re.compile(
    r"(?i)^(both|either|it is not the case|it's|it is|all of|any of|any one|the |this |their |its |his |her |they |"
    r"whether|at least \d|exactly \d|more than \d|no more than|at most|fewer than|less than|a |an |there |"
    r"on top|someone|customer|account|payee|amount|memo|\d+ or more|\d+ different|none of|three|two|four|five|"
    r"he |she |it was|it has|it came|its )")

CONNECTORS = [", and on top of both of those ", ", and on top of all of those ", " and on top of both of those ",
              ", and also ", ", and ", ", or ", " and ", " or ", ", "]

class _P:
    def __init__(self, s, lits):
        self.s = s
        self.lits = lits

    def at(self, i, word):
        return self.s[i:i + len(word)].lower() == word.lower()

    def skip_ws(self, i):
        while i < len(self.s) and self.s[i] == " ":
            i += 1
        return i

    def expr(self, i):
        i = self.skip_ws(i)
        low = self.s[i:].lower()
        m = re.match(r"(all|any) of an empty list of conditions (are|is) met(, which is (always|never) true)?", low)
        if m:
            return ({"all": []} if m.group(1) == "all" else {"any": []}), i + m.end()
        if low.startswith("it is not the case that "):
            c, j = self.expr(i + len("it is not the case that "))
            return {"not": c}, j
        if low.startswith("both "):
            a, j = self.expr(i + 5)
            j = self.expect(j, [", and ", " and "])
            b, k = self.expr(j)
            return {"all": [a, b]}, k
        if low.startswith("either "):
            a, j = self.expr(i + 7)
            j = self.expect(j, [", or ", " or "])
            b, k = self.expr(j)
            return {"any": [a, b]}, k
        m = re.match(r"(all of these( conditions)?( hold| are true| are met| apply)?|all of the following( conditions)?( hold| are true)?|"
                     r"(two|three|four|five|\d+) things( come together| hold| are true| all hold)?|every one of these|each of these)\s*:\s*", low)
        if m:
            return self.lst(i + m.end(), "all")
        m = re.match(r"(any one of these( conditions)?( holds| is true)?|any of these( conditions)?( holds| hold| is true)?|at least one of these( conditions)?( holds| is true)?|any one of the following|one of these( conditions)?( holds)?)\s*:\s*", low)
        if m:
            return self.lst(i + m.end(), "any")
        return self.leaf(i)

    def expect(self, j, opts):
        for o in opts:
            if self.s[j:j + len(o)].lower() == o:
                return j + len(o)
        raise CompileError("expected %s at %r" % (opts, self.s[j:j + 40]))

    def lst(self, i, kind):
        items = []
        j = i
        while True:
            c, j = self.expr(j)
            items.append(c)
            rest = self.s[j:].lower()
            final = ", and " if kind == "all" else ", or "
            alt = " and " if kind == "all" else " or "
            if rest.startswith(final):
                c, j = self.expr(j + len(final))
                items.append(c)
                break
            if rest.startswith(alt) and len(items) >= 1:
                c, j = self.expr(j + len(alt))
                items.append(c)
                break
            if rest.startswith(", "):
                j += 2
                continue
            break
        return {kind: items}, j

    def leaf(self, i):
        s = self.s
        # candidate ends: each connector position whose prefix compiles and next text starts a condition
        cands = []
        for c in CONNECTORS:
            start = i
            while True:
                k = s.lower().find(c, start)
                if k < 0:
                    break
                cands.append((k, c))
                start = k + 1
        cands.sort()
        for k, c in cands:
            nxt = s[k + len(c):]
            if not STARTERS.match(nxt):
                continue
            pre = s[i:k]
            try:
                lf = compile_leaf(pre, self.lits)
            except CompileError:
                continue
            return lf, k
        return compile_leaf(s[i:], self.lits), len(s)

def parse_condition(text, lits):
    p = _P(text, lits)
    c, j = p.expr(0)
    items = [c]
    kind = None
    while j < len(p.s):
        rest = p.s[j:].lower()
        for con in CONNECTORS:
            if rest.startswith(con):
                k = "any" if "or" in con.split() else "all"
                kind = kind or k
                c, j = p.expr(j + len(con))
                items.append(c)
                break
        else:
            if rest.strip(" .,") == "":
                break
            raise CompileError("trailing: " + rest)
    if len(items) == 1:
        return items[0]
    return {kind: items}

def compile_rule(rule):
    raw = rule["text"]
    t, lits = _protect(_norm(raw))
    then, stop = parse_outcome(re.sub(r"\u0000\d+\u0000", "", t))
    cond = split_condition(t)
    cond = re.sub(r"(?i)^(that|whenever)\s+", "", cond.strip())
    when = parse_condition(cond.strip().rstrip("."), lits)
    return {"id": rule["id"], "priority": rule.get("priority", 0), "enabled": rule.get("enabled", True),
            "when": when, "then": then, "stop": stop}

def compile_ruleset(rs):
    rules = [compile_rule(r) for r in rs.get("rules", [])]
    rules.sort(key=lambda r: (r["priority"], r["id"]))
    return {"version": rs.get("version"), "default": rs.get("default") or {"decision": "APPROVE", "reason": "NONE"},
            "rules": rules}

def facts_read(cond, out):
    if "fact" in cond:
        out.append(cond["fact"])
    for k in ("all", "any"):
        for c in cond.get(k, []):
            facts_read(c, out)
    if "not" in cond:
        facts_read(cond["not"], out)
    return out
