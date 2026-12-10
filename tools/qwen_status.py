"""Summarise the local Qwen auditor: is Ollama reachable, is the model pulled, and
what has it proposed (tools/../audit/qwen.jsonl inside the api container)."""
from __future__ import annotations

import collections
import json
import os
import urllib.request

base = os.environ.get("OLLAMA_BASE_URL", "").rstrip("/")
audit = os.path.join(os.environ.get("AUDIT_DIR", "audit"), "qwen.jsonl")
model = os.environ.get("QWEN_MODEL", "qwen3:0.6b")
if not base:
    print("QWEN: OLLAMA_BASE_URL not set (auditor disabled)")
else:
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=5) as r:
            tags = [m["name"] for m in json.loads(r.read()).get("models", [])]
        print(f"QWEN: ollama reachable; models {tags}; {model} pulled: {model in tags}")
    except Exception as exc:
        print("QWEN: ollama not reachable:", repr(exc)[:150])
counts, sample = collections.Counter(), None
if os.path.exists(audit):
    with open(audit, encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            counts[row.get("status")] += 1
            if row.get("status") == "pending_review" and sample is None:
                sample = row
print("QWEN proposals by status:", dict(counts))
if sample:
    print("QWEN sample for:", sample["text"][:100])
    print("   candidates:", json.dumps(sample.get("candidates"), ensure_ascii=False)[:500])

src = collections.Counter()
tpath = os.path.join(os.environ.get("AUDIT_DIR", "audit"), "translations.jsonl")
if os.path.exists(tpath):
    with open(tpath, encoding="utf-8") as fh:
        for line in fh:
            src[json.loads(line).get("probe", {}).get("source", "?")] += 1
print("INSTALLED TRANSLATIONS by deciding model:", dict(src))
