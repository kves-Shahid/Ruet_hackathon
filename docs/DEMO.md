# Explanation video — script (about 4 minutes)

Used only to break ties, so make it concrete: show the thing working, then the one idea
that makes it different.

## 0:00 — What it is (20 s)

"Night Watch is Byte City Bank's rule engine. Events arrive late, twice and out of order;
rules arrive as spoken English and change mid-night. We return exactly one correct answer
per event, within 8 seconds."

Show `README.md` diagram.

## 0:20 — It runs (40 s)

Run `run_local.bat` (or on the VPS: `python3 tools/http_replay.py https://<domain>`).
Show the log lines:

* Night 0 replayed over HTTP in grader order, reversed, and with every delivery duplicated:
  all `OK`, worst latency a few ms.
* Load test: 10 nights at once, 30-request bursts against one balance, a dropped event and
  its late copy: `LOAD TEST PASS`, exactly 20 approvals of 5000 from 100000, `STALE_SEQ`.

## 1:00 — The hard part: English → exact rules (60 s)

Show `app/prober.py`. The desk's wording is fixed (Rule Language §1.7): outcome words and
boundary words never vary. So after Groq translates a rule, Python:

1. reads decision, reason, freeze and stop straight from the text;
2. probes every threshold at N−1, N, N+1 ("2 or more" must match exactly 2);
3. checks every fact is a real keyword (near-misses resolved, the rest re-asked);
4. re-asks Groq once with the exact failing checks, inside the time budget.

Show `tools/groq_eval.py` output from the live run: raw model accuracy vs final accuracy.

## 2:00 — Demo: catch a translation bug (60 s)

In an MCP client connected to `app/mcp_server.py`:

1. `replay_night {"inject": "gte_to_gt"}` → `pass: false`, seq 6 is APPROVE instead of HOLD:
   a `>` written for "2 or more" lets the account takeover through.
2. `probe_rule` on R-ATO-03 with that buggy translation → the failing boundary `2`.
3. `replay_night {"inject": "gte_to_gt", "verify": true, "order": "reversed"}` →
   `pass: true`: the prober repaired it, and the night is identical in another delivery order.

(Without MCP: `python -c "from app.replay import replay_night as r; print(r(inject='gte_to_gt')['pass'], r(inject='gte_to_gt', verify=True, order='reversed')['pass'])"` prints `False True`.)

## 3:00 — How we know it's right (40 s)

* 840 tests; `tests/spec/` (803 of them) written by a separate agent **from the PDFs
  alone**, never seeing the code, so the same model's blind spots in code and tests don't
  coincide.
* Three review agents (Python correctness, silent failures, HTTP layer) found real bugs,
  e.g. a duplicate arriving while its rules compile — each fixed with a regression test.
* CI on every push: lint, tests, Docker build, HTTP replay and load test against the
  container.

## 3:40 — Close (20 s)

"Python owns every decision and every taka; the model only translates, and every
translation is checked before it is trusted."
