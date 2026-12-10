# Constraints per phase, how each is solved, and the options

**Division of labour:** the LLMs (Groq, local Qwen) only translate each English rule into
rule JSON, once, when a ruleset arrives. Every decision on every event — approve / hold /
decline, reason codes, facts, balances, freezes — is computed deterministically in Python
from that JSON (`app/engine.py`, `app/sessions.py`). No LLM call happens per event.

Measured facts are marked **(measured)**. Options marked ★ are the current setting.

## 1. Intake and validation (7 marks)

| Constraint | Solution | Options |
| --- | --- | --- |
| Exact status + error code; FastAPI's own 422 must never appear | Raw body parsed by hand; every framework error rewritten as `{"error":...}` | — |
| Strict JSON types (`true` is not `1`, `"100"` is not 100) | Own validator; `bool` excluded from integers | — |
| Hostile bodies (deep nesting, huge bodies) must still answer JSON | `RecursionError` caught, 1 MB cap → `400 MALFORMED_JSON` | Raise/lower `MAX_BODY_BYTES` |
| 400 must not consume the seq | Validation happens before any state change | — |

## 2. Ordering, duplicates, gaps (12 + 9 marks)

| Constraint | Solution | Options |
| --- | --- | --- |
| Out-of-order within 100 ms stagger | Per-session buffer + one pump task | — |
| Gap timeout 1500 ms, late copies ≥ 4 s later → 409 STALE_SEQ | One timer per gap, measured from the earliest waiting event's arrival; all missing slots below it given up together | ★ give up all at once · per-slot timers (risks 8 s on long runs of drops) |
| Duplicates repeat the **first** answer, even in flight | Results cached per seq; in-flight duplicates share the future (incl. during rule compilation) | — |
| `received_at` has no role | Excluded from payload identity | Include it (stricter mismatch) |

## 3. Ledger and pipeline (10 + 12 marks)

| Constraint | Solution | Options |
| --- | --- | --- |
| Never overspend under ~30 simultaneous requests | One asyncio loop, strictly serial per session **(measured: 10 nights × 30-bursts exact)** | — |
| Capacity per Dhaka clock hour, never refunded | Counter keyed `YYYY-MM-DDTHH` of `ts` (+06:00) | — |
| Several matching rules with different decisions — **not specified** | Most severe wins, reasons de-duplicated in order (`engine.combine`) | ★ severity · first matching rule · ask organizers |
| Restart loses live nights | State in memory, one worker | Persist to SQLite (slower, more code) |
| Memory over 4 days **(measured ~4 KB per event)** | Nights released 2 h after `SESSION_END` | `NW_SESSION_TTL_S` |

## 4. Rule translation by LLMs (18 + 14 marks ride on it)

| Constraint | Solution | Options |
| --- | --- | --- |
| 8 s per request **including** compile | Compile starts on arrival (text-only), 6 s budget, own thread pool | `COMPILE_BUDGET_S` |
| Model is not deterministic **(measured: same text right one run, invented keyword the next)** | 2 Groq + 1 Qwen translations in parallel; first to pass every check wins | ★ `NW_PARALLEL_TRANSLATIONS=2` · 1 (cheaper) · 3 (more robust) |
| Boundary slips (`>` vs `>=`), wrong stop/freeze | Prober: outcome words read from text, thresholds probed at N−1/N/N+1, repaired | — |
| Invented keywords, false UNDEFINED **(measured)** | Near-miss keywords resolved; unknown ones re-asked once with window hints | — |
| Strict schema rejects correct answers **(measured)** | json_object mode | `GROQ_STRICT_SCHEMA=1` |
| Empty generations from long reasoning **(measured)** | Immediate retry with `reasoning_effort=low` | ★ `GROQ_REASONING_EFFORT=medium` · `low` (faster, check accuracy first) |
| Tokens-per-minute limit (250K on your tier) **(measured 429s)** | `max_completion_tokens` 3000, 429 waits using Groq's hint inside the deadline, verified translations cached by text | Lower parallelism · higher tier |
| Unverified translation must not be reused | Only translations that pass every check are cached | — |

## 5. Local LLM (Qwen via Ollama)

| Constraint | Solution | Options |
| --- | --- | --- |
| CPU-only inference is slow; must never block a request | Runs in parallel with Groq under the same deadline; loses the race when Groq is healthy, decides when Groq is down | ★ `qwen3:0.6b` (fast, weaker) · `qwen3:1.7b` (better, slower: `QWEN_MODEL`) |
| Model download at first start | `ollama-init` one-shot pull; auditor retries while it downloads | Pre-pull on the VPS before the lock |
| Shares CPU with the API | Ollama limited to 2 CPUs / 3 GB | `NW_QWEN_TRANSLATE=0` keeps Qwen as auditor only |
| A slow local model must not delay Groq | Separate thread pools; at most 2 Qwen calls in flight, extra ones skipped (never queued) | — |

## 6. Deterministic parser (off by default)

| Constraint | Solution | Options |
| --- | --- | --- |
| LLMs can all fail (outage, quota, timeout) | Rule decisions come from the LLMs; `app/fallback.py` is test tooling (engine checked in isolation: 1000/1000) | ★ `NW_FALLBACK=0` LLMs only · `NW_FALLBACK=1` last resort · `NW_FALLBACK_FIRST=1` |

| No test answers in the application | The live image preloads nothing: recorded Night 0 translations are used only by tests/CI (`NW_RECORDED_RULES` set explicitly there); the parser holds conventions, not case data | — |

## 7. Docker and deployment

| Constraint | Solution | Options |
| --- | --- | --- |
| Public HTTPS, no tunnels | Caddy auto-TLS in `compose.yaml` | Render/Railway (no Ollama there) |
| Every part containerized | api, proxy, ollama, ollama-init, mcp (`compose.yaml`); local stack without TLS (`compose.local.yaml`) | — |
| API must not wait for Qwen | api starts after ollama *starts*, not after the model pull | — |
| Secrets out of git and image | `secrets/groq.env` (git-ignored), `env_file` optional | — |

## 8. Evaluation window (10 Dec 10 PM → 14 Dec 10 PM)

| Constraint | Solution | Options |
| --- | --- | --- |
| Changing the deployment after the deadline scores **zero** | Deploy workflow refuses after the lock; no auto-update | — |
| Must stay up 4 days | `restart: unless-stopped`; enable Docker on boot | Uptime monitor on `/health` |
| Groq key must keep working | Fund the account; deterministic fallback + Qwen cover outages | — |

## Still open (cannot be closed from the code)

1. **Multi-rule combination** is not in the documents — current: most severe wins. Ask the organizers.
2. **Hidden wording** differs from every test set; measured accuracy is 14/14 desk-style rules
   and 148/148 suite rules, not a guarantee. The prober catches boundary, outcome, keyword and
   negation slips; it cannot catch a wrong but well-formed structure.
3. **Local Qwen accuracy** is not yet measured on real hardware (Ollama image still downloading
   on the dev PC); on CPU it mostly loses the race to Groq and matters when Groq is down.
4. **VPS**: HTTPS, uptime and the live Groq check must be verified there before 10 PM.
