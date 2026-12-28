"""HTTP surface (Vercel Python function).

Routes:
  GET  /api/health   liveness plus which model is configured
  GET  /api/meta     example questions, policy defaults, eval summary
  POST /api/run      {"question": str, "options": {...}} -> run result
  GET  /api/replay   recorded runs (used when a live model call is not wanted)
  GET  /api/eval     the committed evaluation results

The function is deliberately thin: `dispatch()` holds the routing so the same
code runs under the local dev server (dev.py) and on Vercel.
"""

from __future__ import annotations

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from crosscheck.llm import LLMError, client_from_env  # noqa: E402
from crosscheck.orchestrator import Orchestrator  # noqa: E402
from crosscheck.tools import Retriever  # noqa: E402

RETRIEVER_CACHE: dict = {}
EXAMPLES = [
    {
        "label": "Supported answer",
        "question": "How does the Hippo signalling pathway limit organ size in mammals?",
    },
    {
        "label": "Numbers get checked",
        "question": "What share of adults worldwide have hypertension, and how many people does that represent?",
    },
    {
        "label": "Nothing to retrieve",
        "question": "What did the Zyrelyx judges say about entry 4471 in the January 2027 review?",
    },
]


def dispatch(method: str, path: str, body: bytes = b"", headers: dict | None = None):
    """Return (status_code, payload_dict)."""
    route = path.rstrip("/").split("/")[-1]
    if route in ("", "index") and path.rstrip("/").endswith("api"):
        route = "meta"

    if method == "GET" and route == "health":
        return 200, {"ok": True,
                     "model": os.environ.get("LLM_MODEL", "openai/gpt-oss-120b"),
                     "fallback": os.environ.get("LLM_FALLBACK_MODEL", "qwen/qwen3.8-27b"),
                     "key_present": bool(os.environ.get("GROQ_API_KEY"))}

    if method == "GET" and route == "meta":
        return 200, {"examples": EXAMPLES, "eval": _read_json("eval/results.json"),
                     "policy": {"min_coverage": 0.7, "max_rounds": 2, "deadline_ms": 40000}}

    if method == "GET" and route == "replay":
        return 200, {"runs": _read_json("eval/replays.json") or []}

    if method == "GET" and route == "eval":
        return 200, _read_json("eval/results.json") or {"status": "not run"}

    if method == "POST" and route == "run":
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return 400, {"error": "body must be JSON"}
        question = (payload.get("question") or "").strip()
        if not question:
            return 400, {"error": "question is required"}
        if len(question) > 400:
            return 400, {"error": "question must be under 400 characters"}

        options = payload.get("options") or {}
        chaos = [c for c in (options.get("chaos") or [])
                 if c in ("llm_500", "bad_json", "source_timeout")]
        if chaos:
            RETRIEVER_CACHE.clear()
        try:
            client = client_from_env(chaos=chaos)
        except LLMError as exc:
            return 503, {"error": f"model not configured: {exc}"}

        orchestrator = Orchestrator(
            client=client,
            retriever=Retriever(cache=RETRIEVER_CACHE, chaos=chaos),
            options={"min_coverage": float(options.get("min_coverage", 0.7)),
                     "max_rounds": int(options.get("max_rounds", 2))},
        )
        started = time.time()
        result = orchestrator.run(question)
        result["served_ms"] = int((time.time() - started) * 1000)
        result["chaos"] = chaos
        return 200, result

    return 404, {"error": f"no route for {method} {path}"}


def _read_json(relative: str):
    path = os.path.join(ROOT, relative)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


# ----------------------------------------------------------------- Vercel entry
try:
    from http.server import BaseHTTPRequestHandler

    class handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._respond("GET")

        def do_POST(self):  # noqa: N802
            self._respond("POST")

        def do_OPTIONS(self):  # noqa: N802
            self._send(204, {})

        def _respond(self, method: str):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            status, payload = dispatch(method, self.path, body, dict(self.headers))
            self._send(status, payload)

        def _send(self, status: int, payload: dict):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

except ImportError:  # pragma: no cover - only on a runtime without http.server
    handler = None
