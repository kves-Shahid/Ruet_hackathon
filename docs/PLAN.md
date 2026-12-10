# Night Watch — plan with constraints

The team's implementation plan (`Night_Watch_Implementation_Plan.md`, v2) with every
constraint found in the problem statement, rule language and rulebook. Items marked
**CHANGED** differ from v2.

## Hard constraints

| # | Constraint | Source | Consequence for the build |
| --- | --- | --- | --- |
| 1 | Submissions lock **10 Dec 10:00 PM**; no commits or redeploys after | PS §4, RB | Freeze CI deploys at lock; submit the deployed commit hash |
| 2 | Service up and **unchanged until 14 Dec 10:00 PM**; changing the deployment after the deadline scores **zero** | RB Evaluation | **CHANGED**: uptime target is 14 Dec, not 12 Dec. No auto-deploy, no `:latest` pulls, `restart: unless-stopped`, Groq balance must last 4 days |
| 3 | Public HTTPS base URL; localhost and expiring tunnels are not accepted | RB What to Submit | Caddy with a real domain on the VPS |
| 4 | README: setup, tech stack, **AI tools used**; credit **every** library, API, model and dataset | RB §4.1 | README credits FastAPI, Uvicorn, Groq gpt-oss-20b, Qwen, MCP SDK, ECC (MIT) |
| 5 | New GitHub repo created after the reveal, committed regularly | RB §4.1 | `kves-Shahid/Ruet_hackathon`, one push per phase |
| 6 | Every member must be able to explain the code; organizers may call a walkthrough | RB | Keep the code small; `docs/` explains each part |
| 7 | 8 s per `/decide`, **including** time an event is held back and compile time | PS §12, RL §1.8 | Compile on arrival (state-independent), 6 s compile budget, 7.5 s request budget |
| 8 | Gap timeout 1500 ms; out-of-order stagger ≤ 100 ms; late copies ≥ 4 s after give-up | PS §6.2 | One timer per gap, give up all missing slots below the first waiting event |
| 9 | Bursts of ~30 requests, several nights at once | PS §12 | One asyncio loop, one worker, per-session pump |
| 10 | `/health` ready within 90 s of first call | PS §12 | Container starts in seconds; Qwen is never on the request path |
| 11 | A 422 is never the expected answer | RL §1.8 | **CHANGED**: ACK a ruleset when at least one enabled rule compiles; 422 only if none does |
| 12 | Duplicate must repeat *our own* first answer | PS §11 | Results cached per seq, shared futures for in-flight duplicates |
| 13 | Strict JSON types; booleans are not numbers | RL §1.4 | Custom validator and evaluator; FastAPI request validation unused |
| 14 | Rules mention undefined concepts on purpose | RL §1.1, §1.6 | Compiler maps them to `UNDEFINED` → missing |
| 15 | Hidden nights change accounts, thresholds and wording | PS §14 | Nothing from Night 0 is hard-coded; Night 0 is a test only |

## Architecture changes from v2

* **State in memory, one worker** (as v2). A restart loses live nights; there are no reruns.
* **Deterministic prober (new core piece)**: the desk's outcome words and boundary words
  are fixed (RL §1.7), so `app/prober.py` reads decision, reason, freeze and stop straight
  from the text and probes every threshold at N−1, N, N+1. It repairs unambiguous `>`/`>=`
  slips and re-asks Groq once with the failing checks. This replaces Qwen as the
  correctness gate; Qwen stays an optional, off-path auditor.
* **No HTTP client dependency**: Groq and Ollama are called with the standard library,
  so the runtime needs only FastAPI and Uvicorn.
* **Independent spec tests**: `tests/spec/` was written by a separate agent from the PDFs
  alone (ECC `ai-regression-testing`: the same model writing and reviewing code shares
  blind spots).

## Risks still open

* Multi-rule combination and gap reset behaviour are assumptions (see `docs/contract.md`).
* Groq strict JSON-schema support for deeply nested `anyOf` is unverified; the compiler
  falls back to `json_object` mode plus local validation.
* Ollama on the same VPS competes for CPU; it runs with limits and can be disabled
  (`OLLAMA_BASE_URL` unset) without affecting answers.
