# Night Watch — Byte City Bank's real-time rule engine

Byte City AI Hackathon · RUET CSE Fest 2K27 · Mission 01.

One HTTPS service with `GET /health` and `POST /decide`. It puts each banking night back
in order, keeps every balance exact under concurrent and duplicate deliveries, turns the
risk desk's spoken English rules into exact rules with an LLM, **verifies every translation
deterministically**, and returns the one correct response per event.

## Dashboard for judges (React)

Open the service's base URL in a browser (`https://<domain>/`, locally `http://localhost:8000/`):
**Overview** (live counters, which LLM translated each rule), **Live nights** (each night's timeline,
balances and the LLM-compiled rules), **Rule translator** (type a rule in English, watch Groq translate
it and the deterministic checks verify it; rate-limited, `NW_UI_TRANSLATE=0` disables it) and
**Test results**. React 18 from a CDN, no build step: `app/static/index.html`, API in `app/ui.py`.

## How it works

```
Grader ─HTTPS─► Caddy ─► FastAPI (/decide)
                           │ validate (exact 400 codes) → dedupe / 409 → per-session buffer
                           │ SESSION_START / RULES_UPDATE: compile starts on arrival ──► Groq gpt-oss-20b
                           ▼                                                             │
                     per-session pump (strict seq order, gap timer)          prober: outcome words +
                           │                                                  boundary probes N-1/N/N+1,
                           ▼                                                  repair + one re-ask
                     engine + ledger (Python): pipeline, features, facts             │
                                                                       audit JSONL ──► optional Qwen (Ollama)
MCP server (stdio, private) ─► probe_rule · replay_night · get_audit
```

| Part | File |
| --- | --- |
| HTTP surface, raw-body parsing | `app/api.py` |
| Validation → exact error codes | `app/validation.py` |
| Ordering, idempotency, ledger, pipeline, built-in facts | `app/sessions.py` |
| Operators, rule selection, decision combination | `app/engine.py` |
| Keyword table as data; features | `app/keywords.py`, `app/features.py` |
| English → rule (Groq), cache, parallel compile | `app/compiler.py` |
| Deterministic translation checks and repair | `app/prober.py` |
| Off-path audit + Qwen proposals | `app/audit.py` |

Design notes and every constraint: `docs/PLAN.md`. Deployment: `docs/DEPLOY.md`.
Video script: `docs/DEMO.md`. Load test: `tools/load_test.py`. Constraints and options per phase: `docs/CONSTRAINTS.md`. Spec-to-test map and open
assumptions: `docs/contract.md`.

## Run locally

**Windows + Docker Desktop:** double-click `run_local.bat`. It builds the image, starts the
container on http://localhost:8000, replays Night 0 over HTTP in three delivery orders,
runs the load test, and (if `secrets\groq.env` holds `GROQ_API_KEY=...`) the live Groq
evaluation. Everything is logged to `local_run.log`.

**Any OS, without Docker:**

```bash
pip install -r requirements-dev.txt
export GROQ_API_KEY=...            # or NW_RECORDED_RULES=fixtures/recorded_rules.json for offline runs
uvicorn app.api:app --host 0.0.0.0 --port 8000 --workers 1
pytest -q                          # no network or API key needed
```

Environment: `GROQ_API_KEY`, `GROQ_MODEL` (default `openai/gpt-oss-20b`),
`GROQ_REASONING_EFFORT` (default `medium`), `GROQ_MAX_TOKENS` (default 3000),
`GROQ_STRICT_SCHEMA` (default off; Groq's strict mode rejected a correct nested answer in
live testing), `NW_RECORDED_RULES`, `AUDIT_DIR`,
`OLLAMA_BASE_URL` (optional), `QWEN_MODEL` (default `qwen3:0.6b`).

Run exactly **one** worker: all session state lives in one process.

## Measured results

| Check | Result |
| --- | --- |
| Night 0 over HTTP (grader order, reversed, all duplicated) — local Docker | all OK, worst latency 5 ms |
| Load test: 10 concurrent nights × 30-request bursts, duplicates, dropped event | PASS, ledger exact, STALE_SEQ correct |
| Night 0 with **live** Groq compilation (no recorded rules) — local Docker | PASS |
| Live translation eval, 14 desk-style rules (`tools/groq_eval.py`) | **14/14** (runs 1–4 found the issues fixed in the compiler: strict-schema rejection, rate limits, keyword near-misses, false UNDEFINED, empty generations) |
| Rule compile latency (gpt-oss-20b, medium reasoning, 2 parallel translations) | 0.6–1.5 s typical, worst 4.5 s, budget 6 s |
| **1000-case edge suite over HTTP, Groq deciding every rule** (`run_llm_edge.bat`) | **1000/1000** in 68 s; 148/148 translations by Groq, 0 by the parser (first run 996/1000: a simplified double negation, now rejected by the prober) |
| Same suite, engine only (test-only reference translations) | 1000/1000, also in CI on every push |
| Test suite | 843 passing (803 written independently from the PDFs) |
| CI (GitHub Actions) | lint, tests, MCP smoke, Docker build, HTTP replay and load test against the container |

## Tests

* `tests/test_night0.py` — Night 0 in grader order, with duplicates, and reversed.
* `tests/test_pipeline.py` — races, gaps, stale/mismatch, validation, holds, capacity,
  verdicts, freezes, internal transfers, isolation, compile failures.
* `tests/spec/` — written by a **separate agent from the PDFs alone**, without seeing the
  implementation, so the same model's blind spots in code and tests don't coincide.

## Tech stack

Python 3.12 · FastAPI · Uvicorn · asyncio · Groq API (`openai/gpt-oss-20b`, strict JSON
schema) · Ollama + Qwen3 0.6B (optional audit) · MCP Python SDK · Docker Compose · Caddy ·
GitHub Actions.

## AI tools used

* **Claude (Anthropic) via Claude Code** — coding assistant for design, implementation and
  tests; a second Claude agent wrote `tests/spec/` independently from the specification.
* **Groq `openai/gpt-oss-20b`** — runtime translation of English rules.
* **Qwen3 0.6B via Ollama** — optional offline proposals of rule test cases (reviewed, never
  authoritative).

## Credits

* [FastAPI](https://github.com/fastapi/fastapi), [Starlette](https://github.com/encode/starlette),
  [Pydantic](https://github.com/pydantic/pydantic), [Uvicorn](https://github.com/encode/uvicorn) (MIT/BSD)
* [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (MIT)
* [Groq](https://console.groq.com) API; [gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b) (Apache-2.0)
* [Qwen3](https://huggingface.co/Qwen/Qwen3-0.6B) (Apache-2.0) via [Ollama](https://ollama.com) (MIT)
* [Caddy](https://caddyserver.com) (Apache-2.0), [pytest](https://pytest.org) (MIT)
* [ECC — Everything Claude Code](https://github.com/affaan-m/ECC) by Affaan Mustafa (MIT):
  skills and agents in `.claude/` (`verification-loop`, `ai-regression-testing`,
  `fastapi-patterns`, `python-testing`, `tdd-workflow`, `mcp-server-patterns`,
  `docker-patterns`, `security-review`, `team-agent-orchestration`; agents
  `fastapi-reviewer`, `python-reviewer`, `tdd-guide`, `security-reviewer`, `spec-miner`,
  `silent-failure-hunter`, `code-reviewer`). License: `.claude/ECC-LICENSE`.
* Problem, rule language and Night 0 fixture: RUET CSE Fest 2K27 organizers.
