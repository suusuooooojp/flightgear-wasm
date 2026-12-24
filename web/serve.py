#!/usr/bin/env python3
"""HTTP server with COOP/COEP headers for Emscripten pthreads (SharedArrayBuffer).

Supports both local development (defaults to 127.0.0.1:8080) and cloud hosts
such as Render (binds 0.0.0.0:$PORT automatically when PORT is set).
"""
import http.server
import json
import mimetypes
import os
import sys

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/plain", ".wgsl")
mimetypes.add_type("text/plain", ".stg")
mimetypes.add_type("text/plain", ".ac")
mimetypes.add_type("text/plain", ".nas")
mimetypes.add_type("application/xml", ".xml")
mimetypes.add_type("image/x-rgb", ".rgb")
mimetypes.add_type("application/octet-stream", ".btg")

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "8080"))
ROOT = sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(os.path.abspath(__file__))
HOST = os.environ.get("HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
NO_CACHE = os.environ.get("FG_NO_CACHE", "0") == "1"


class COOPCOEPHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/healthz":
            wasm_ok = os.path.isfile(os.path.join(ROOT, "fgfs.wasm"))
            js_ok = os.path.isfile(os.path.join(ROOT, "fgfs.js"))
            fgdata_ok = os.path.isdir(os.path.join(ROOT, "fgdata"))
            payload = json.dumps({
                "status": "ok" if (wasm_ok and js_ok and fgdata_ok) else "degraded",
                "wasm": wasm_ok,
                "js": js_ok,
                "fgdata": fgdata_ok,
            }).encode("utf-8")
            self.send_response(200 if (wasm_ok and js_ok and fgdata_ok) else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        super().do_GET()

    def end_headers(self):
        # Required for SharedArrayBuffer / Emscripten pthreads
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        req_path = self.path.split("?", 1)[0]
        if NO_CACHE or req_path in ("/", "/index.html", "/healthz"):
            self.send_header("Cache-Control", "no-store")
        elif req_path.startswith("/fgdata/") or req_path.endswith(".wasm"):
            self.send_header("Cache-Control", "public, max-age=3600")
        else:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[serve] {self.address_string()} - {fmt % args}\n")


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer((HOST, PORT), COOPCOEPHandler)
    print(f"Serving {ROOT} on http://{HOST}:{PORT} (COOP/COEP enabled)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
