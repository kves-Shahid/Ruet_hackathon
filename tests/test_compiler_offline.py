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
    rate_limit_first = False
    empty_unless_low = False

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Mock.calls.append(body)
        if self.path == "/api/chat":                       # Ollama (local Qwen)
            good = dict(BUGGY, when={"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                                             {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
                        stop=False)
            out = {"message": {"content": json.dumps(good)}}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(out).encode())
            return
        if Mock.rate_limit_first and len(Mock.calls) == 1:
            self.send_response(429)
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Rate limit reached ... Please try again in 200ms."}}')
            return
        if Mock.empty_unless_low and body.get("reasoning_effort") != "low":
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Failed to validate JSON.","code":"json_validate_failed",'
                             b'"failed_generation":""}}')
            return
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


def _serve():
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    Mock.calls = []
    srv = HTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_strict_mode_fallback_then_prober_repairs_boundary_and_stop():
    Mock.rate_limit_first = False
    srv = _serve()
    try:
        comp = GroqCompiler("test-key", model="openai/gpt-oss-20b")
        comp.parallel = 1                    # one request at a time, to check the HTTP sequence
        comp.use_schema = True               # opt-in mode (GROQ_STRICT_SCHEMA=1)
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


def test_default_is_json_object_and_rate_limit_is_waited_out():
    Mock.rate_limit_first = True
    srv = _serve()
    try:
        comp = GroqCompiler("test-key", model="openai/gpt-oss-20b")
        comp.parallel = 1                    # one request at a time, to check the HTTP sequence
        comp.URL = f"http://127.0.0.1:{srv.server_port}/openai/v1/chat/completions"
        t0 = time.monotonic()
        rule = asyncio.run(comp.compile_text(R03, time.monotonic() + 6))
        took = time.monotonic() - t0
    finally:
        srv.shutdown()
        Mock.rate_limit_first = False
    assert [c["response_format"]["type"] for c in Mock.calls] == ["json_object", "json_object"]
    assert Mock.calls[0]["max_completion_tokens"] == 3000
    assert 0.2 <= took < 2.0
    assert rule["when"]["all"][0]["op"] == "gte"


def test_empty_generation_retries_with_low_reasoning():
    Mock.rate_limit_first, Mock.empty_unless_low = False, True
    srv = _serve()
    try:
        comp = GroqCompiler("test-key", model="openai/gpt-oss-20b")
        comp.parallel = 1                    # one request at a time, to check the HTTP sequence
        comp.URL = f"http://127.0.0.1:{srv.server_port}/openai/v1/chat/completions"
        rule = asyncio.run(comp.compile_text(R03, time.monotonic() + 6))
    finally:
        srv.shutdown()
        Mock.empty_unless_low = False
    assert [c["reasoning_effort"] for c in Mock.calls][:2] == ["medium", "low"]
    assert rule["when"]["all"][0]["op"] == "gte"


def test_local_qwen_decides_when_groq_is_unavailable():
    srv = _serve()
    try:
        comp = GroqCompiler("", model="openai/gpt-oss-20b")      # no Groq key
        comp.ollama = f"http://127.0.0.1:{srv.server_port}"
        comp.qwen_translate = True
        rule = asyncio.run(comp.compile_text(R03, time.monotonic() + 6))
    finally:
        srv.shutdown()
    qwen_calls = [c for c in Mock.calls if c.get("model", "").startswith("qwen")]
    assert qwen_calls and qwen_calls[0]["format"] == "json" and qwen_calls[0]["think"] is False
    assert rule["when"]["all"][0] == {"fact": "f.failed_logins_45m", "op": "gte", "value": 2}
    assert comp.sources == {"qwen": 1}
