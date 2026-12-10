# Contract table

Every behaviour the grader checks, where it is specified, and the test that pins it.
PS = Problem Statement, RL = Rule Language, RB = Byte City Rulebook.

| Source | Input | Expected behaviour | Test |
| --- | --- | --- | --- |
| PS §5 | `GET /health` | 200 `{"status":"ok"}` | deploy smoke test |
| PS §8.4 | body not JSON / not an object | 400 `MALFORMED_JSON` | `test_malformed_json` |
| PS §8.4 | required field absent or `null` | 400 `MISSING_FIELD` (`memo` and `first_seen` value may be null; `first_seen` key required) | `test_validation_codes` |
| PS §8.4 | `amount` 0, negative, 1.5, `"100"`, `true`; unknown rail; malformed ts | 400 `INVALID_FIELD` | `test_validation_codes` |
| PS §8.4 | unknown `type` / session / account (incl. INTERNAL payee) | 400 `UNKNOWN_TYPE` / `UNKNOWN_SESSION` / `UNKNOWN_ACCOUNT` | `test_validation_codes` |
| PS §8.4 | 400 event | no state change, seq slot stays free | `test_invalid_event_does_not_take_its_seq` |
| PS §6 | duplicate seq, same payload | exact first response, even after rule changes | `test_duplicate_returns_first_answer_even_after_rules_change` |
| PS §8.4 | duplicate seq, different payload | 409 `PAYLOAD_MISMATCH` (`received_at` ignored) | `test_payload_mismatch_and_received_at_ignored` |
| PS §6.2 | gap in seq | wait `gap_timeout_ms`, then give the slot up | `test_gap_skips_then_stale_seq` |
| PS §8.4 | late copy of a given-up slot | 409 `STALE_SEQ` | `test_gap_skips_then_stale_seq` |
| PS §6 | events out of order within the gap | processed in seq order | `test_out_of_order_within_gap_is_reordered`, Night 0 |
| PS §3 | simultaneous withdrawals | never overspend | `test_concurrent_withdrawals_never_overspend` |
| PS §6 | several nights at once | fully isolated | `test_sessions_are_isolated` |
| PS §10.2 | money pipeline | credit → frozen → funds → rules → capacity → freeze → apply | `test_pipeline.py` |
| PS §10.3 | HOLD over hourly capacity | APPROVE `["HOLD_CAPACITY_EXCEEDED"]`, matched_rules kept, capacity never returns | `test_hold_capacity_per_dhaka_hour_and_verdicts` |
| PS §10.4 | verdicts | FRAUD releases / LEGIT captures an open hold; FRAUD on a TRANSFER flags its payee | `test_fraud_verdict_flags_payee_and_freeze`, `test_internal_transfer_credit_and_legit_capture` |
| PS §10.1 | INTERNAL transfer | approved credits receiver now; held credits on LEGIT | `test_internal_transfer_credit_and_legit_capture` |
| PS §8.2 | facts | every feature/built-in read by an enabled rule; null if missing; no `event.*` | Night 0 seq 6, `tests/spec` |
| RL §1.4 | operators | strict JSON types, missing → false (incl. neq, not_in) | `tests/spec/test_operators_spec.py` |
| RL §1.6 | features | key, filter, inclusive window, current-event rule, empty value | `tests/spec/test_features_spec.py` |
| RL §1.8 | ruleset cannot compile | 422, consumes seq, duplicate repeats 422, previous rules kept | `test_compile_failure_422_keeps_previous_rules_and_duplicate_repeats` |
| RL §1.8 | failed SESSION_START | night exists, default applies | `test_failed_start_uses_default` |

## Assumptions pending organizer clarification

1. **Several matched rules with different decisions** (not defined): most severe wins
   (DECLINE > HOLD > APPROVE), as PS §10.2 step 6 ("any matched DECLINE rule") implies.
   Reason codes: all matched rules' reasons in evaluation order, de-duplicated, `NONE`
   dropped unless nothing else remains. Isolated in `app/engine.py::combine`.
2. **Consecutive missing seqs**: one gap timer per gap; when it expires every missing slot
   below the earliest waiting event is given up together (bounds waits to one
   `gap_timeout_ms`, well inside 8 s).
3. **Duplicate detection** compares the payload without `received_at` (PS §7.2: it has no role).
4. **Partially compiled ruleset**: a rule that cannot be compiled is left out and the
   update is ACKed; 422 only when no enabled rule compiles (the expected answer is always ACK).
