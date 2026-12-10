"""MCP smoke test: start the server over stdio, initialize, list tools, call each once.

Usage: python tools/mcp_smoke.py   (exit code 0 on success)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R03 = ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and "
       "their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, "
       "and keep checking the rest.")
BUGGY = {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gt", "value": 2},
                          {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
         "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}


def _payload(result) -> dict:
    if getattr(result, "structuredContent", None):
        sc = result.structuredContent
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    return json.loads(result.content[0].text)


async def main() -> int:
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [ROOT, os.environ.get("PYTHONPATH")])))
    params = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_server"], cwd=ROOT, env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = sorted(t.name for t in (await session.list_tools()).tools)
            print("tools:", names)
            assert names == ["get_audit", "probe_rule", "replay_night"], names

            probe = _payload(await session.call_tool("probe_rule", {"text": R03, "compiled": BUGGY}))
            print("probe_rule: before ok =", probe["before"]["ok"], "| after ok =", probe["after"]["ok"])
            assert probe["before"]["ok"] is False and probe["after"]["ok"] is True

            bug = _payload(await session.call_tool("replay_night", {"inject": "gte_to_gt"}))
            fixed = _payload(await session.call_tool("replay_night", {"inject": "gte_to_gt", "verify": True,
                                                                      "order": "reversed"}))
            print("replay with bug: pass =", bug["pass"], "| with prober, reversed order: pass =", fixed["pass"])
            assert bug["pass"] is False and fixed["pass"] is True

            audit = _payload(await session.call_tool("get_audit", {}))
            print("get_audit keys:", sorted(audit))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
