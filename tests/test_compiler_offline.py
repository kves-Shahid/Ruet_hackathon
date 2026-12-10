"""GroqCompiler against a local mock of the chat-completions API (no network, no key)."""
import asyncio
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from app.compiler import GroqCompiler

R03 = ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and "
       "their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, "
       "and keep checking the rest.")
BUGGY = {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gt", "value": 2},
                          {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
         "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": True}


class Mock(BaseHTTPRequestHandler):
    calls: list = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Mock.calls.append(body)
        if body["response_format"]["type"] == "json_schema":
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"json_validate_failed"}}')
            return
        out = {"choices": [{"message": {"content": json.dumps(BUGGY)}}]}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(out).encode())

    def log_message(self, *a):
        pass


def test_strict_mode_fallback_then_prober_repairs_boundary_and_stop():
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    srv = HTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        comp = GroqCompiler("test-key", model="openai/gpt-oss-20b")
        comp.URL = f"http://127.0.0.1:{srv.server_port}/openai/v1/chat/completions"
        audit = []
        comp.on_compiled = lambda text, rule, report: audit.append(report)
        rule = asyncio.run(comp.compile_text(R03, time.monotonic() + 6))
    finally:
        srv.shutdown()
    assert [c["response_format"]["type"] for c in Mock.calls][:2] == ["json_schema", "json_object"]
    assert Mock.calls[0]["reasoning_effort"] == "medium" and Mock.calls[0]["temperature"] == 0
    assert rule["when"]["all"][0] == {"fact": "f.failed_logins_45m", "op": "gte", "value": 2}
    assert rule["stop"] is False and rule["then"] == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER",
                                                       "freeze": False}
    assert audit and audit[-1]["ok"] is True
