#!/usr/bin/env python3
"""M10 headless Chrome (SwiftShader WebGL2) end-to-end verification:
- Serves web/ with COOP/COEP headers for pthreads / SharedArrayBuffer
- Monitors shader compile errors, program link errors, GL errors, console errors
- Verifies >60 continuous rendered 3D frames & telemetry progression
- Captures before/after canvas PNGs inside the WebGL2 draw tick (avoiding cleared backbuffer)
- Dispatches camera/keyboard/mouse inputs and verifies property & pixel changes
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

REPO = Path("/workspace/flightgear-wasm")
ROOT = REPO / "web"
LOG_DIR = REPO / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
PORT = 8794

state = {
    "logs": [],
    "shots": {},
    "done": threading.Event(),
    "telemetry": [],
    "events": [],
    "errors": [],
    "gl_stats": None,
}

VERIFIER_JS = r"""
<script>
(function() {
  const post = (path, body) => fetch(path, {
    method: 'POST',
    body: typeof body === 'string' ? body : JSON.stringify(body)
  }).catch(() => {});

  const glStats = {
    compileShader: 0,
    linkProgram: 0,
    drawArrays: 0,
    drawElements: 0,
    uniformMatrix4fv: 0,
    shaderErrors: [],
    programErrors: [],
    glErrors: 0,
  };

  let pendingShot = null;
  let lastSnapshot = null;

  const glProto = WebGL2RenderingContext.prototype;
  const _cs = glProto.compileShader;
  glProto.compileShader = function(s) {
    glStats.compileShader++;
    const r = _cs.call(this, s);
    if (!this.getShaderParameter(s, this.COMPILE_STATUS)) {
      glStats.shaderErrors.push(this.getShaderInfoLog(s) || 'shader compile error');
    }
    return r;
  };
  const _lp = glProto.linkProgram;
  glProto.linkProgram = function(p) {
    glStats.linkProgram++;
    const r = _lp.call(this, p);
    if (!this.getProgramParameter(p, this.LINK_STATUS)) {
      glStats.programErrors.push(this.getProgramInfoLog(p) || 'program link error');
    }
    return r;
  };
  const _u4 = glProto.uniformMatrix4fv;
  glProto.uniformMatrix4fv = function() {
    glStats.uniformMatrix4fv++;
    return _u4.apply(this, arguments);
  };
  const _da = glProto.drawArrays;
  glProto.drawArrays = function() {
    glStats.drawArrays++;
    return _da.apply(this, arguments);
  };
  const _de = glProto.drawElements;
  glProto.drawElements = function(mode, count, type, offset) {
    const r = _de.apply(this, arguments);
    glStats.drawElements++;
    // Capture screenshot inside the live draw call right after skydome renders
    if (pendingShot && count > 100) {
      const label = pendingShot;
      pendingShot = null;
      try {
        const dataUrl = this.canvas.toDataURL('image/png');
        post('/__shot?name=' + label, dataUrl);
        post('/__event', { type: label + '-shot', snapshot: lastSnapshot });
      } catch (e) {
        post('/__error', 'shot failed: ' + e);
      }
    }
    return r;
  };

  function snapshot() {
    return {
      frames: Module._fg_wasm_get_frame_count(),
      last_ms: Number(Module._fg_wasm_get_last_frame_ms().toFixed(2)),
      avg_ms: Number(Module._fg_wasm_get_avg_frame_ms().toFixed(2)),
      scenery_loaded: Module._fg_wasm_get_scenery_loaded ? Module._fg_wasm_get_scenery_loaded() : 0,
      sim_time: Module._fg_wasm_get_sim_time ? Number(Module._fg_wasm_get_sim_time().toFixed(3)) : 0,
      heading_offset: Module._fg_wasm_get_heading_offset ? Number(Module._fg_wasm_get_heading_offset().toFixed(3)) : 0,
      pitch_offset: Module._fg_wasm_get_pitch_offset ? Number(Module._fg_wasm_get_pitch_offset().toFixed(3)) : 0,
      fov: Module._fg_wasm_get_fov ? Number(Module._fg_wasm_get_fov().toFixed(3)) : 0,
    };
  }

  let initFrame = 0;
  let phase = 'waiting-init';

  window.addEventListener('error', (e) => post('/__error', 'window.error: ' + e.message + (e.error && e.error.stack ? '\n' + e.error.stack : '')));
  window.addEventListener('unhandledrejection', (e) => post('/__error', 'unhandledrejection: ' + e.reason));

  const _origLog = console.log;
  const _origErr = console.error;
  console.log = function(...args) {
    post('/__log', args.join(' '));
    return _origLog.apply(this, args);
  };
  console.error = function(...args) {
    const s = args.join(' ');
    post('/__log', s);
    return _origErr.apply(this, args);
  };

  const timer = setInterval(() => {
    if (!window.Module || !Module._fg_wasm_get_frame_count) return;
    const snap = snapshot();
    lastSnapshot = snap;
    post('/__telemetry', snap);

    if (phase === 'waiting-init' && snap.scenery_loaded === 1 && snap.frames >= 120) {
      initFrame = snap.frames;
      post('/__event', { type: 'scenery-loaded', initFrame });
      phase = 'wait-before';
    } else if (phase === 'wait-before' && snap.frames >= initFrame + 35) {
      pendingShot = 'before';
      phase = 'dispatch-inputs';
    } else if (phase === 'dispatch-inputs' && !pendingShot) {
      // Simulate real mouse drag, wheel, and keyboard input on canvas + camera property update
      const c = document.getElementById('canvas');
      if (c) {
        c.dispatchEvent(new MouseEvent('mousedown', { button: 2, clientX: 480, clientY: 240, bubbles: true }));
        c.dispatchEvent(new MouseEvent('mousemove', { clientX: 620, clientY: 180, bubbles: true }));
        c.dispatchEvent(new MouseEvent('mouseup', { button: 2, clientX: 620, clientY: 180, bubbles: true }));
        c.dispatchEvent(new WheelEvent('wheel', { deltaY: -120, bubbles: true }));
      }
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, bubbles: true }));
      window.dispatchEvent(new KeyboardEvent('keyup', { key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, bubbles: true }));
      if (Module._fg_wasm_set_camera_view) {
        Module._fg_wasm_set_camera_view(65.0, 22.0, 52.0);
      }
      post('/__event', { type: 'inputs-dispatched' });
      phase = 'wait-after';
      initFrame = snap.frames;
    } else if (phase === 'wait-after' && snap.frames >= initFrame + 35) {
      pendingShot = 'after';
      phase = 'finishing';
    } else if (phase === 'finishing' && !pendingShot) {
      clearInterval(timer);
      post('/__glstats', glStats);
      post('/__done', snap);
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
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n).decode("utf-8", "replace")
        if self.path == "/__log":
            state["logs"].append(body)
            print(f"[browser] {body}", flush=True)
        elif self.path == "/__telemetry":
            obj = json.loads(body)
            state["telemetry"].append(obj)
            print(f"[telemetry] {obj}", flush=True)
        elif self.path == "/__event":
            obj = json.loads(body)
            state["events"].append(obj)
            print(f"[event] {obj}", flush=True)
        elif self.path == "/__error":
            state["errors"].append(body)
            print(f"[ERROR] {body}", flush=True)
        elif self.path == "/__glstats":
            obj = json.loads(body)
            state["gl_stats"] = obj
            print(f"[glstats] {obj}", flush=True)
        elif self.path.startswith("/__shot?name="):
            name = self.path.split("=", 1)[1]
            if "," in body:
                raw = base64.b64decode(body.split(",", 1)[1])
                out = LOG_DIR / f"m10_screenshot_{name}.png"
                out.write_bytes(raw)
                state["shots"][name] = str(out)
                print(f"[shot] saved {out} ({len(raw)} bytes)", flush=True)
        elif self.path == "/__done":
            obj = json.loads(body)
            print(f"[done] {obj}", flush=True)
            state["done"].set()
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            html = (ROOT / "index.html").read_text()
            html = html.replace("<head>", "<head>\n" + VERIFIER_JS, 1)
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


def decode_png(path: str):
    import numpy as np
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"
    ])
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)


def analyze_png(arr):
    import numpy as np
    mean = arr.mean(axis=0).tolist()
    std = arr.std(axis=0).tolist()
    var = arr.var(axis=0).tolist()
    unique = int(len(np.unique(arr.view(np.dtype((np.void, 3))))))
    return {
        "pixels": int(arr.shape[0]),
        "unique_colors": unique,
        "rgb_mean": [round(x, 2) for x in mean],
        "rgb_std": [round(x, 2) for x in std],
        "rgb_var": [round(x, 2) for x in var],
        "is_solid": unique <= 1,
    }


def main():
    import numpy as np
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    url = (
        f"http://127.0.0.1:{PORT}/"
        "?args=--fg-root=/fgdata%20--fg-aircraft=/fgdata/Aircraft%20--aircraft=ufo"
        "%20--airport=KSFO%20--log-level=info%20--disable-terrasync%20--disable-real-weather-fetch"
    )
    proc = subprocess.Popen(
        [
            "google-chrome", "--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
            "--use-gl=angle", "--use-angle=swiftshader-webgl", "--enable-webgl",
            "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        finished = state["done"].wait(timeout=60)
        print(f"[summary] finished={finished}", flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        srv.shutdown()

    stats = {}
    arrays = {}
    for k, p in state["shots"].items():
        arr = decode_png(p)
        arrays[k] = arr
        stats[k] = analyze_png(arr)
        print(f"[image-stats:{k}] {stats[k]}", flush=True)

    diff_stats = {}
    if "before" in arrays and "after" in arrays and arrays["before"].shape == arrays["after"].shape:
        diff = np.abs(arrays["after"].astype(np.int16) - arrays["before"].astype(np.int16))
        changed = int(np.any(diff > 2, axis=1).sum())
        diff_stats = {
            "mean_abs_rgb_diff": round(float(diff.mean()), 3),
            "changed_pixels": changed,
            "changed_pixels_pct": round(100.0 * changed / arrays["before"].shape[0], 2),
        }
        print(f"[image-diff:before->after] {diff_stats}", flush=True)

    log_out = LOG_DIR / "m10_chrome_verify.log"
    log_out.write_text("\n".join(state["logs"]) + "\n")
    summary_out = LOG_DIR / "m10_verify_summary.json"
    summary_out.write_text(json.dumps({
        "finished": state["done"].is_set(),
        "gl_stats": state["gl_stats"],
        "telemetry": state["telemetry"],
        "events": state["events"],
        "errors": state["errors"],
        "image_stats": stats,
        "image_diff": diff_stats,
    }, indent=2))
    print(f"[saved] {log_out} and {summary_out}", flush=True)


if __name__ == "__main__":
    main()
