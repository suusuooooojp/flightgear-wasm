#!/usr/bin/env python3
"""Verify FlightGear WASM running in dedicated OffscreenCanvas pthread Worker mode."""
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time

WEB_DIR = "/workspace/flightgear-wasm/web"
LOG_OUT = "/workspace/flightgear-wasm/logs/m13_offscreen_verify.log"
PORT = 8795

state = {
    "lines": [],
    "errors": [],
    "worker_mode_confirmed": False,
    "max_frame": 0,
    "done": False,
}
lock = threading.Lock()

HOOK_JS = r"""<script>
(() => {
  const post = (p, body) => {
    try { fetch(p, { method: 'POST', body: String(body), keepalive: true }); } catch (_) {}
  };
  window.addEventListener('error', (e) => post('/__err', e.message + (e.error && e.error.stack ? '\n' + e.error.stack : '')));
  window.addEventListener('unhandledrejection', (e) => post('/__err', String(e.reason)));
  const _log = console.log;
  const _err = console.error;
  console.log = function(...args) {
    post('/__log', '[log] ' + args.join(' '));
    return _log.apply(this, args);
  };
  console.error = function(...args) {
    post('/__log', '[err] ' + args.join(' '));
    return _err.apply(this, args);
  };
  const waitModule = setInterval(() => {
    if (window.Module && window.Module.printErr) {
      const origPrintErr = window.Module.printErr;
      window.Module.printErr = (t) => { post('/__log', '[stderr] ' + t); origPrintErr(t); };
      const origPrint = window.Module.print;
      window.Module.print = (t) => { post('/__log', '[stdout] ' + t); origPrint(t); };
      clearInterval(waitModule);
    }
  }, 10);
})();
</script>"""


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=WEB_DIR, **kwargs)

    def end_headers(self):
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/index.html") or self.path == "/" or self.path.startswith("/?"):
            with open(os.path.join(WEB_DIR, "index.html"), "r", encoding="utf-8") as f:
                html = f.read()
            html = html.replace("<head>", "<head>\n" + HOOK_JS, 1)
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        with lock:
            if self.path == "/__err":
                state["errors"].append(body)
                state["lines"].append(f"[ERROR] {body}")
                print(f"[ERROR] {body}", flush=True)
            elif self.path == "/__log":
                state["lines"].append(body)
                if "mode=offscreen-worker" in body and "GraphicsWindowEmscripten" in body:
                    state["worker_mode_confirmed"] = True
                if "[wasm-frame] frame=" in body:
                    try:
                        fr = int(body.split("[wasm-frame] frame=")[1].split()[0])
                        if fr > state["max_frame"]:
                            state["max_frame"] = fr
                        if fr >= 120:
                            state["done"] = True
                    except Exception:
                        pass
                if any(k in body for k in ["mode=offscreen-worker", "[wasm-frame]", "browser fetch", "942050", "KSFO.btg", "fg-loader"]):
                    print(body, flush=True)
        self.send_response(204)
        self.end_headers()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


def main():
    os.makedirs(os.path.dirname(LOG_OUT), exist_ok=True)
    srv = Server(("127.0.0.1", PORT), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    prof = tempfile.mkdtemp(prefix="fg_offscreen_")
    url = (
        f"http://127.0.0.1:{PORT}/?mode=offscreen"
        "&args=--fg-root%3D/fgdata+--fg-scenery%3D/fgdata/Scenery+--fg-aircraft%3D/fgdata/Aircraft+--aircraft%3Dufo+--airport%3DKSFO+--disable-splash-screen+--log-level%3Dinfo"
    )
    chrome_cmd = [
        "google-chrome",
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu-sandbox",
        "--use-gl=angle",
        "--use-angle=swiftshader-webgl",
        "--enable-webgl",
        "--enable-webgl2",
        "--ignore-gpu-blocklist",
        "--disable-dev-shm-usage",
        f"--user-data-dir={prof}",
        url,
    ]
    proc = subprocess.Popen(chrome_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    try:
        while time.time() - t0 < 40.0:
            time.sleep(0.5)
            with lock:
                if state["done"] or state["errors"]:
                    time.sleep(1.0)
                    break
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        srv.shutdown()
        shutil.rmtree(prof, ignore_errors=True)

    with lock:
        with open(LOG_OUT, "w", encoding="utf-8") as f:
            f.write("\n".join(state["lines"]) + "\n")
        summary = {
            "worker_mode_confirmed": state["worker_mode_confirmed"],
            "max_frame": state["max_frame"],
            "error_count": len(state["errors"]),
            "errors": state["errors"],
            "done": state["done"],
            "elapsed_sec": round(time.time() - t0, 2),
        }
        print("\n=== OFFSCREEN WORKER SUMMARY ===")
        print(json.dumps(summary, indent=2))
        with open("/workspace/flightgear-wasm/logs/m13_offscreen_summary.json", "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)


if __name__ == "__main__":
    main()
