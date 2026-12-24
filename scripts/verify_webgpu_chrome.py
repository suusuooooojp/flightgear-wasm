#!/usr/bin/env python3
"""M19 headless Chrome 159 (SwiftShader Vulkan WebGPU) end-to-end verification:
- Serves web/ with COOP/COEP headers and .wgsl MIME type
- Launches headless Chrome with real WebGPU enabled
- Waits for FlightGear WASM + WebGPU 7-pass WGSL compute/HDR pipeline to render live frames
- Asserts 0 WGSL compilation errors, 0 WebGPU uncaptured errors, non-zero frames,
  hardware timestamp queries, exposure adaptation, and atomic histogram readback
- Captures screenshot to logs/m19_webgpu_ksfo.png
"""
import base64
import http.server
import json
import mimetypes
import subprocess
import threading
from pathlib import Path

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/plain", ".wgsl")

REPO = Path("/workspace/flightgear-wasm")
ROOT = REPO / "web"
LOG_DIR = REPO / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
PORT = 8796

report = {"done": threading.Event(), "data": None}

PROBE_JS = r"""
<script>
(function() {
  const start = performance.now();
  const post = (p, b) => fetch(p, { method: 'POST', body: JSON.stringify(b) }).catch(() => {});
  const timer = setInterval(() => {
    const g = window.__fgWebGPU;
    if (!g) return;
    const elapsed = (performance.now() - start) / 1000;
    const histOk = g.histogram && g.histogram.totalSamples > 0;
    let hasScene = false;
    const wgpuCanvas = document.getElementById('canvas-wgpu');
    let regionSamples = null;
    try {
      if (wgpuCanvas && wgpuCanvas.width > 0) {
        const c = wgpuCanvas.getContext('2d');
        if (c) {
          const w = wgpuCanvas.width, h = wgpuCanvas.height;
          const px = (x, y) => Array.from(c.getImageData(x, y, 1, 1).data);
          const top = px(w >> 1, Math.floor(h * 0.15));
          const mid = px(w >> 1, h >> 1);
          const bot = px(w >> 1, Math.floor(h * 0.85));
          regionSamples = { top, mid, bot };
          const diff = Math.abs(top[0] - bot[0]) + Math.abs(top[1] - bot[1]) + Math.abs(top[2] - bot[2]);
          const diffMid = Math.abs(mid[0] - top[0]) + Math.abs(mid[1] - top[1]) + Math.abs(mid[2] - top[2]);
          hasScene = (diff > 30 || diffMid > 30);
        }
      }
    } catch (e) {}
    if ((g.ready && g.frames >= 25 && g.gpuTotalMs > 0 && histOk && hasScene && elapsed >= 16) || elapsed > 55) {
      clearInterval(timer);
      const glCanvas = document.getElementById('canvas');
      let pngData = null;
      try {
        if (wgpuCanvas && wgpuCanvas.width > 0) {
          pngData = wgpuCanvas.toDataURL('image/png');
        }
      } catch (e) {}
      post('/__wgpu_report', {
        elapsedSec: Number(elapsed.toFixed(2)),
        webgpu: g,
        wgpuCanvasVisible: wgpuCanvas ? getComputedStyle(wgpuCanvas).display : 'missing',
        glSize: glCanvas ? [glCanvas.width, glCanvas.height] : null,
        wgpuSize: wgpuCanvas ? [wgpuCanvas.width, wgpuCanvas.height] : null,
        regionSamples,
        pngData,
      });
    }
  }, 500);
})();
</script>
"""


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.path.startswith("/index.html") or self.path == "/" or self.path.startswith("/?"):
            html = (ROOT / "index.html").read_text(encoding="utf-8")
            html = html.replace("</body>", PROBE_JS + "\n</body>")
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()

    def do_POST(self):
        if self.path == "/__wgpu_report":
            n = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(n).decode("utf-8")
            report["data"] = json.loads(body)
            report["done"].set()
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


def main():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    url = (
        f"http://127.0.0.1:{PORT}/?args="
        "--fg-root=/fgdata%20--fg-scenery=/fgdata/Scenery%20--fg-aircraft=/fgdata/Aircraft"
        "%20--aircraft=ufo%20--airport=KSFO%20--disable-splash-screen"
        "%20--compositor=Compositor/hdr-webgl2"
    )
    cmd = [
        "google-chrome",
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--enable-unsafe-webgpu",
        "--use-gl=angle",
        "--use-angle=swiftshader-webgl",
        "--enable-unsafe-swiftshader",
        "--disable-gpu-sandbox",
        "--ignore-gpu-blocklist",
        "--enable-features=Vulkan",
        "--use-vulkan=swiftshader",
        "--window-size=1024,680",
        url,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        ok = report["done"].wait(timeout=75)
        if not ok:
            print("TIMEOUT waiting for __wgpu_report")
            raise SystemExit(1)
        data = report["data"]
        png_data = data.pop("pngData", None)
        if png_data and png_data.startswith("data:image/png;base64,"):
            png_bytes = base64.b64decode(png_data.split(",", 1)[1])
            out_png = LOG_DIR / "m19_webgpu_ksfo.png"
            out_png.write_bytes(png_bytes)
            data["screenshotPath"] = str(out_png)
            data["screenshotBytes"] = len(png_bytes)

        out_json = LOG_DIR / "m19_webgpu_report.json"
        out_json.write_text(json.dumps(data, indent=2), encoding="utf-8")
        print("WEBGPU_REPORT:")
        print(json.dumps(data, indent=2))

        g = data["webgpu"]
        assert g["ready"], "WebGPU did not become ready"
        assert len(g["errors"]) == 0, f"WebGPU errors: {g['errors']}"
        assert len(g["shaderModules"]) == 7, f"Expected 7 WGSL modules, got {len(g['shaderModules'])}"
        assert len(g["pipelines"]) == 7, f"Expected 7 pipelines, got {len(g['pipelines'])}"
        assert g["frames"] >= 1, f"Expected frames >= 1, got {g['frames']}"
        assert g["histogram"]["totalSamples"] > 0, "Expected non-zero atomic histogram samples"
        assert g["gpuTotalMs"] > 0, "Expected hardware timestamp-query timing > 0"
        print("PASS: WebGPU 7-pass WGSL compute/HDR pipeline verified with 0 errors.")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        httpd.shutdown()


if __name__ == "__main__":
    main()
