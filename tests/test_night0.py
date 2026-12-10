"""Night 0 (P-03) replayed exactly as the grader sends it, plus reordered variants."""
import asyncio
import json

from tests.helpers import load_recorded, make_app, post

NIGHT = json.load(open("fixtures/night0.json", encoding="utf-8"))


def _strip(body):
    return {k: v for k, v in body.items() if k != "explanation"} if isinstance(body, dict) else body


def _replay(order_waves):
    async def go():
        app = make_app(load_recorded())
        by_seq = {d["event"]["seq"]: d for d in NIGHT["deliveries"]}
        results = {}
        for wave in order_waves:
            outs = await asyncio.gather(*(post(app, by_seq[s]["event"]) for s in wave))
            for s, o in zip(wave, outs):
                results.setdefault(s, []).append(o)
        return results
    return asyncio.run(go())


def _check(results):
    for d in NIGHT["deliveries"]:
        seq = d["event"]["seq"]
        for status, body in results[seq]:
            assert status == d["status"], (seq, status, body)
            assert _strip(body) == _strip(d["body"]), (seq, body)


def test_night0_grader_order():
    # Grader: seq waves 1, 2, then the out-of-order wave [4, 3], then 5, 6, 7.
    _check(_replay([[1], [2], [4, 3], [5], [6], [7]]))


def test_night0_seq6_explanation_names_rule_and_facts():
    res = _replay([[1], [2], [4, 3], [5], [6], [7]])
    expl = res[6][0][1]["explanation"]
    assert "R-ATO-03" in expl and "f.failed_logins_45m=2" in expl


def test_night0_in_order_and_with_duplicates():
    _check(_replay([[1], [2], [3], [4], [5], [6, 6], [6], [7]]))


def test_night0_everything_after_start_in_one_burst():
    _check(_replay([[1], [7, 6, 5, 4, 3, 2]]))
