"""Private MCP server (stdio) for the team: inspect, probe and replay rules.

Tools
* probe_rule   — check a translation of an English rule against the desk's
                 conventions; compiles it with Groq first if no translation is given.
* replay_night — replay a bundled night in a chosen delivery order, optionally with
                 a deliberately injected translation bug, with or without the prober.
* get_audit    — translations and Qwen proposals recorded for a rule hash (or the latest).

stdout carries protocol messages only; logs go to stderr.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

from mcp.server.mcpserver import MCPServer  # noqa: E402

from app import prober  # noqa: E402
from app.audit import rule_hash  # noqa: E402
from app.compiler import GroqCompiler, normalize  # noqa: E402
from app.replay import ORDERS, replay_night as _replay  # noqa: E402

server = MCPServer(
    name="night-watch",
    instructions="Night Watch team tools: probe rule translations, replay nights, read audits.",
)


@server.tool()
def probe_rule(text: str, compiled: dict | None = None) -> dict:
    """Check a compiled rule against its English text.

    `compiled` is {"when": condition, "then": {"decision","reason","freeze"}, "stop": bool}
    (or the flat {"when","decision","reason","freeze","stop"}). If omitted and
    GROQ_API_KEY is set, the text is compiled with Groq first.
    Returns recognised boundary comparisons with their N-1/N/N+1 probes, failing
    examples, unchecked clauses, outcome fixes, and the repaired rule.
    """
    source = "given"
    if compiled is None:
        key = os.environ.get("GROQ_API_KEY", "").strip()
        if not key:
            return {"error": "no translation given and GROQ_API_KEY is not set"}
        comp = GroqCompiler(key)
        compiled = asyncio.run(comp.compile_rule_raw(text, time.monotonic() + 20))
        source = "groq"
    rule = normalize(compiled)
    before = prober.probe(text, rule)
    repaired, after = prober.repair(text, rule)
    return {"source": source, "boundaries_in_text": prober.boundaries(text),
            "outcome_in_text": prober.parse_outcome(text), "before": before.as_dict(),
            "repaired_rule": repaired, "after": after.as_dict()}


@server.tool()
def replay_night(fixture_id: str = "night0", order: str = "grader", inject: str | None = None,
                 verify: bool = False) -> dict:
    """Replay a bundled night on a fresh isolated instance with recorded translations.

    order: grader | in_order | reversed | duplicates.
    inject: optional deliberate translation bug: gte_to_gt | lte_to_lt | drop_stop.
    verify: run the deterministic prober (and its repairs) on every translation.
    Returns per-sequence status/decision vs expected, field diffs, final balances, timing.
    """
    if order not in ORDERS:
        return {"error": f"order must be one of {list(ORDERS)}"}
    return _replay(fixture_id, order, inject=inject, verify=verify)


@server.tool()
def get_audit(rule_hash_or_text: str = "", limit: int = 5) -> dict:
    """Recorded translations, probe reports and Qwen candidates for a rule.

    Pass a 16-char rule hash, the rule's exact text, or nothing for the latest entries.
    """
    directory = os.environ.get("AUDIT_DIR", "audit")
    key = rule_hash_or_text
    if key and len(key) != 16:
        key = rule_hash(key)
    out: dict[str, list] = {}
    for name in ("translations.jsonl", "qwen.jsonl"):
        path = os.path.join(directory, name)
        rows = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not key or row.get("hash") == key:
                        rows.append(row)
        out[name.split(".")[0]] = rows[-limit:]
    return {"hash": key or None, **out}


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
