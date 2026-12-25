#!/usr/bin/env python3
"""HTTP server with COOP/COEP headers for Emscripten pthreads (SharedArrayBuffer).

Supports both local development (defaults to 127.0.0.1:8080) and cloud hosts
such as Render (binds 0.0.0.0:$PORT automatically when PORT is set).
Also exposes /terrasync/<path> to stream worldwide FlightGear scenery tiles
on demand from SourceForge without bundling tens of GB into the container.
"""
import http.server
import json
import mimetypes
import os
import posixpath
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

TERRASYNC_UPSTREAM = os.environ.get("FG_TERRASYNC_URL", "https://flightgear.sourceforge.net/scenery/")
TERRASYNC_ALLOWED_PREFIXES = ("Objects/", "Models/", "Terrain/", "Airports/")
TERRASYNC_SAFE_RE = re.compile(r"^[A-Za-z0-9_./-]+$")

# Strictly allowlisted official upstream FlightGear asset mirrors (no open proxy).
# Note: c172p uses raw.githubusercontent.com because jsDelivr rejects >50MB/large GitHub repos.
CDN_UPSTREAMS = {
    "fgdata": "https://gitlab.com/flightgear/fgdata/-/raw/release/2024.1/",
    "c172p": "https://raw.githubusercontent.com/c172p-team/c172p/master/",
    "scenery": "https://flightgear.sourceforge.net/scenery/",
}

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

    def _serve_cdn_proxy(self, req_path: str):
        # Expected: /cdn/<source>/<relative/path>
        parts = req_path[len("/cdn/"):].split("/", 1)
        if len(parts) != 2 or parts[0] not in CDN_UPSTREAMS:
            self.send_error(404, "Unknown CDN namespace")
            return
        source, raw_rel = parts
        rel = urllib.parse.unquote(raw_rel).lstrip("/")
        norm = posixpath.normpath(rel)
        if not norm or norm == "." or norm.startswith("..") or norm.startswith("/") or "/../" in f"/{norm}/":
            self.send_error(400, "Invalid CDN path")
            return
        upstream_url = CDN_UPSTREAMS[source] + norm
        last_err = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(upstream_url, headers={"User-Agent": "flightgear-wasm-vfs/1.0"})
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = resp.read()
                    ctype = mimetypes.guess_type(norm)[0] or resp.headers.get("Content-Type") or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("X-FG-CDN-Source", source)
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.end_headers()
                    self.wfile.write(data)
                return
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (502, 503, 504) and attempt == 0:
                    continue
                self.send_error(e.code, f"Upstream CDN error: {e.reason}")
                return
            except Exception as e:
                last_err = e
                if attempt == 0:
                    continue
                self.send_error(502, f"CDN proxy failed: {e}")
                return
        self.send_error(502, f"CDN proxy failed: {last_err}")

    def do_GET(self):
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/healthz":
            wasm_ok = os.path.isfile(os.path.join(ROOT, "fgfs.wasm"))
            js_ok = os.path.isfile(os.path.join(ROOT, "fgfs.js"))
            fgdata_ok = os.path.isdir(os.path.join(ROOT, "fgdata"))
            payload = json.dumps({
                "status": "ok" if (wasm_ok and js_ok and fgdata_ok) else "degraded",
                "wasm": wasm_ok,
                "js": js_ok,
                "fgdata": fgdata_ok,
                "terrasync_proxy": True,
                "cdn_proxy": sorted(CDN_UPSTREAMS.keys()),
            }).encode("utf-8")
            self.send_response(200 if (wasm_ok and js_ok and fgdata_ok) else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if clean_path.startswith("/cdn/"):
            self._serve_cdn_proxy(clean_path)
            return
        if clean_path.startswith("/terrasync/"):
            rel = clean_path[len("/terrasync/"):]
            if (
                not rel
                or ".." in rel
                or not TERRASYNC_SAFE_RE.match(rel)
                or not rel.startswith(TERRASYNC_ALLOWED_PREFIXES)
            ):
                self.send_error(400, "Invalid TerraSync path")
                return
            upstream_url = TERRASYNC_UPSTREAM.rstrip("/") + "/" + rel
            try:
                req = urllib.request.Request(upstream_url, headers={"User-Agent": "flightgear-wasm-terrasync/1.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = resp.read()
                    ctype = mimetypes.guess_type(rel)[0] or resp.headers.get("Content-Type", "application/octet-stream")
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(data)
            except urllib.error.HTTPError as e:
                self.send_error(e.code, f"Upstream TerraSync error: {e.reason}")
            except Exception as e:
                self.send_error(502, f"TerraSync proxy failed: {e}")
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
        elif req_path.startswith(("/fgdata/", "/terrasync/", "/cdn/")) or req_path.endswith(".wasm"):
            self.send_header("Cache-Control", "public, max-age=86400")
        else:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[serve] {self.address_string()} - {fmt % args}\n")


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer((HOST, PORT), COOPCOEPHandler)
    print(f"Serving {ROOT} on http://{HOST}:{PORT} (COOP/COEP + /terrasync + /cdn proxy enabled)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
