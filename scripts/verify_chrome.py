import http.server, json, mimetypes, os, subprocess, sys, threading, time

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/javascript", ".js")
ROOT = "/workspace/flightgear-wasm/web"
logs = []
done = threading.Event()

class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)
    def end_headers(self):
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()
    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n).decode("utf-8", "replace")
        logs.append(body)
        print(f"[browser] {body}", flush=True)
        if "postRun reached" in body or "exited with code" in body or "aborted" in body:
            done.set()
        self.send_response(204)
        self.end_headers()
    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            html = open(os.path.join(ROOT, "index.html")).read()
            hook = """<script>
const _origAppend = appendLog;
</script>"""
            # Inject beacon right inside appendLog
            html = html.replace(
                "      if (prefix === 'stderr') console.error(line.trim());\n      else console.log(line.trim());",
                "      if (prefix === 'stderr') console.error(line.trim());\n      else console.log(line.trim());\n      fetch('/__log', {method:'POST', body: line.trim()}).catch(()=>{});"
            )
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        return super().do_GET()
    def log_message(self, fmt, *args):
        pass

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8790), Handler)
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()

proc = subprocess.Popen([
    "google-chrome",
    "--headless=new",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--use-gl=angle",
    "--use-angle=swiftshader-webgl",
    "--enable-webgl",
    "--enable-unsafe-swiftshader",
    "--ignore-gpu-blocklist",
    "http://127.0.0.1:8790/"
], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

done.wait(timeout=30)
time.sleep(1)
proc.terminate()
try: proc.wait(timeout=5)
except subprocess.TimeoutExpired: proc.kill()
srv.shutdown()
print(f"Total browser log events: {len(logs)}")
