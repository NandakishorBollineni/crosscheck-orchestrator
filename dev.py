"""Local dev server: serves public/ and routes /api/* to the same dispatch()
the Vercel function uses. No dependencies.

    python3 dev.py            # http://127.0.0.1:8000
"""

from __future__ import annotations

import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "api"))

from index import dispatch  # noqa: E402

STATIC_TYPES = {".html": "text/html; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".mp4": "video/mp4",
                ".json": "application/json"}


class DevHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            self._api("GET")
        else:
            self._static(path)

    def do_POST(self):  # noqa: N802
        self._api("POST")

    def _api(self, method: str):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        status, payload = dispatch(method, self.path, body, dict(self.headers))
        import json
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path: str):
        if path in ("/", ""):
            path = "/index.html"
        target = os.path.normpath(os.path.join(ROOT, "public", path.lstrip("/")))
        if not target.startswith(os.path.join(ROOT, "public")) or not os.path.isfile(target):
            self.send_error(404)
            return
        ext = os.path.splitext(target)[1]
        with open(target, "rb") as handle:
            data = handle.read()
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep the demo output readable
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"crosscheck dev server on http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), DevHandler).serve_forever()
