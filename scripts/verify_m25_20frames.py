#!/usr/bin/env python3
"""M25 headless Chrome 159 verification:
- Serves web/ with COOP/COEP headers and .wgsl MIME type
- Launches headless Chrome with real WebGPU enabled + CDP remote debugging
- Verifies C++ log fixes (0 glGetError 1280, 0 Duplicate add of sample-group, 0 Nasal errors)
- Verifies full upstream top menu bar (#fg-menubar) loaded from /fgdata/gui/menubar.xml
- Captures 20 consecutive live viewport screenshots (WebGPU canvas + #fg-menubar overlay)
- Computes exact 20-screenshot average MAE & RMSE (both /255 and % of 255) against
  logs/upstream_desktop_ksfo_noon.png
- Saves logs/m25_upstream_vs_webgpu_sbs.png and logs/m25_20frame_report.json
"""
import base64
import hashlib
import http.server
import json
import mimetypes
import os
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/plain", ".wgsl")

REPO = Path("/workspace/flightgear-wasm")
ROOT = REPO / "web"
LOG_DIR = REPO / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
UPSTREAM_PNG = LOG_DIR / "upstream_desktop_ksfo_noon.png"
PORT = 8797
CDP_PORT = 9229


class SimpleWS:
    """Minimal RFC6455 WebSocket client using Python stdlib only."""
    def __init__(self, ws_url: str):
        assert ws_url.startswith("ws://")
        rest = ws_url[5:]
        host_port, path = rest.split("/", 1)
        path = "/" + path
        host, port = host_port.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        self._buf = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("WebSocket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send_json(self, obj: dict):
        payload = json.dumps(obj).encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv_json(self) -> dict:
        while True:
            b0, b1 = self._recv_exact(2)
            opcode = b0 & 0x0F
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            data = self._recv_exact(length)
            if opcode == 0x8:
                raise EOFError("WS close frame")
            if opcode == 0x9:
                # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x00]))
                continue
            if opcode == 0x1:
                return json.loads(data.decode("utf-8"))

    def call(self, method: str, params: dict | None = None, on_event=None) -> dict:
        self._id += 1
        cid = self._id
        msg = {"id": cid, "method": method}
        if params:
            msg["params"] = params
        self.send_json(msg)
        while True:
            resp = self.recv_json()
            if resp.get("id") == cid:
                if "error" in resp:
                    raise RuntimeError(f"CDP error in {method}: {resp['error']}")
                return resp.get("result", {})
            elif on_event and "method" in resp:
                on_event(resp)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass


def decode_png_rgb(png_bytes: bytes, w: int, h: int) -> np.ndarray:
    raw = subprocess.check_output(
        [
            "ffmpeg", "-v", "error", "-i", "pipe:0",
            "-vf", f"scale={w}:{h}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        input=png_bytes,
    )
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)


def img_stats(arr: np.ndarray) -> dict:
    f = arr.astype(np.float32)
    luma = 0.2126 * f[:, :, 0] + 0.7152 * f[:, :, 1] + 0.0722 * f[:, :, 2]
    mx = f.max(axis=2)
    mn = f.min(axis=2)
    sat = np.where(mx > 1e-3, (mx - mn) / mx, 0.0) * 100.0
    gx = np.abs(luma[:, 1:] - luma[:, :-1]).mean()
    gy = np.abs(luma[1:, :] - luma[:-1, :]).mean()
    return {
        "meanRGB": [round(float(x), 2) for x in f.mean(axis=(0, 1))],
        "meanLuma": round(float(luma.mean()), 2),
        "stdLuma": round(float(luma.std()), 2),
        "saturationPct": round(float(sat.mean()), 2),
        "clippedWhitePct": round(float((mx >= 254).mean() * 100.0), 2),
        "clippedBlackPct": round(float((mx <= 1).mean() * 100.0), 2),
        "edgeGrad": round(float(0.5 * (gx + gy)), 3),
        "topBandRGB": [round(float(x), 1) for x in f[30:150].mean(axis=(0, 1))],
        "midBandRGB": [round(float(x), 1) for x in f[150:300].mean(axis=(0, 1))],
        "botBandRGB": [round(float(x), 1) for x in f[300:].mean(axis=(0, 1))],
    }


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
        f"--remote-debugging-port={CDP_PORT}",
        "--window-size=1024,720",
        url,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ws = None
    console_lines = []

    def on_event(evt):
        if evt.get("method") == "Runtime.consoleAPICalled":
            args = evt.get("params", {}).get("args", [])
            txt = " ".join(str(a.get("value", a.get("description", ""))) for a in args)
            console_lines.append(txt)

    try:
        # Wait for CDP target
        ws_url = None
        for _ in range(50):
            try:
                data = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2).read())
                for target in data:
                    if target.get("type") == "page" and "127.0.0.1" in target.get("url", ""):
                        ws_url = target["webSocketDebuggerUrl"]
                        break
                if ws_url:
                    break
            except Exception:
                pass
            time.sleep(0.25)
        if not ws_url:
            raise RuntimeError("Could not connect to Chrome CDP")

        ws = SimpleWS(ws_url)
        ws.call("Runtime.enable", on_event=on_event)
        ws.call("Page.enable", on_event=on_event)

        # Wait until FlightGear WASM + WebGPU + MenuBar are ready and rendered >= 20 frames
        t0 = time.time()
        ready_state = None
        while time.time() - t0 < 65:
            res = ws.call(
                "Runtime.evaluate",
                {
                    "expression": """(() => {
                        const g = window.__fgWebGPU || null;
                        const mb = window.__fgMenuBar || null;
                        const vp = document.querySelector('.viewport-stack');
                        const r = vp ? vp.getBoundingClientRect() : null;
                        let groundSettled = false;
                        try {
                            const wc = document.getElementById('canvas-wgpu');
                            const c = wc ? wc.getContext('2d') : null;
                            if (c && wc.width > 0) {
                                const px = c.getImageData(wc.width >> 1, Math.floor(wc.height * 0.78), 1, 1).data;
                                // Blue loading screen has B >> R+30; settled grey-green ground has |B-R| < 25
                                groundSettled = (px[0] > 50 && Math.abs(px[2] - px[0]) < 25);
                            }
                        } catch (e) {}
                        return {
                            ready: !!(g && g.ready && g.frames >= 20 && g.histogram && g.histogram.totalSamples > 0),
                            groundSettled,
                            frames: g ? g.frames : 0,
                            errors: g ? g.errors : [],
                            gpuTotalMs: g ? g.gpuTotalMs : 0,
                            gpuTotalAvgMs: g ? g.gpuTotalAvgMs : 0,
                            exposure: g ? g.exposure : 0,
                            avgLuma: g ? g.avgLuma : 0,
                            preset: g ? g.preset : null,
                            histogram: g ? g.histogram : null,
                            menubar: mb,
                            rect: r ? { x: r.x, y: r.y, width: r.width, height: r.height } : null
                        };
                    })()""",
                    "returnByValue": True,
                },
                on_event=on_event,
            )
            val = res.get("result", {}).get("value", {})
            if val.get("ready") and val.get("menubar", {}).get("ready") and val.get("groundSettled") and (time.time() - t0) >= 18:
                ready_state = val
                break
            time.sleep(0.5)

        if not ready_state:
            raise RuntimeError(f"Timed out waiting for WebGPU+MenuBar ready. Last console count={len(console_lines)}")

        rect = ready_state["rect"]
        clip = {
            "x": rect["x"],
            "y": rect["y"],
            "width": rect["width"],
            "height": rect["height"],
            "scale": 1,
        }

        # Load upstream reference image at exact viewport size (960x480)
        W, H = 960, 480
        upstream_bytes = UPSTREAM_PNG.read_bytes()
        upstream_arr = decode_png_rgb(upstream_bytes, W, H).astype(np.float32)
        upstream_stats = img_stats(upstream_arr.astype(np.uint8))

        # Capture 20 consecutive live frames
        per_frame = []
        last_arr = None
        last_png = None
        for i in range(20):
            # Advance a frame slightly so each screenshot samples live WebGPU output
            shot = ws.call(
                "Page.captureScreenshot",
                {"format": "png", "clip": clip, "fromSurface": True},
                on_event=on_event,
            )
            png_bytes = base64.b64decode(shot["data"])
            arr = decode_png_rgb(png_bytes, W, H).astype(np.float32)
            diff = arr - upstream_arr
            mae = float(np.abs(diff).mean())
            rmse = float(np.sqrt((diff * diff).mean()))
            per_frame.append({
                "index": i + 1,
                "MAE": round(mae, 3),
                "MAE_pct": round(mae / 255.0 * 100.0, 3),
                "RMSE": round(rmse, 3),
                "RMSE_pct": round(rmse / 255.0 * 100.0, 3),
            })
            last_arr = arr.astype(np.uint8)
            last_png = png_bytes
            time.sleep(0.18)

        # Compute exact 20-frame average metrics
        maes = [x["MAE"] for x in per_frame]
        rmses = [x["RMSE"] for x in per_frame]
        avg_mae = float(np.mean(maes))
        avg_rmse = float(np.mean(rmses))

        # Save latest WebGPU frame and side-by-side comparison PNG
        (LOG_DIR / "m25_webgpu_frame20.png").write_bytes(last_png)
        sbs = np.concatenate([upstream_arr.astype(np.uint8), last_arr], axis=1)
        sbs_path = LOG_DIR / "m25_upstream_vs_webgpu_sbs.png"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W*2}x{H}", "-i", "pipe:0",
                str(sbs_path),
            ],
            input=sbs.tobytes(),
            check=True,
        )

        # Check C++ & Nasal & WebGPU log lines
        log_checks = {
            "glGetError_1280": [l for l in console_lines if "glGetError() -> 1280" in l or "glGetError() -> 0x500" in l],
            "duplicate_sample_group": [l for l in console_lines if "Duplicate add of sample-group" in l],
            "nasal_errors": [l for l in console_lines if "Nasal runtime error" in l or "Nasal parse error" in l],
            "wgsl_or_wgpu_errors": ready_state.get("errors", []),
        }

        report = {
            "elapsedSec": round(time.time() - t0, 2),
            "webgpuFrames": ready_state["frames"],
            "webgpuPreset": ready_state["preset"],
            "webgpuGpuTotalMs": ready_state["gpuTotalMs"],
            "webgpuGpuAvgMs": ready_state["gpuTotalAvgMs"],
            "webgpuExposure": ready_state["exposure"],
            "webgpuAvgLuma": ready_state["avgLuma"],
            "webgpuHistogram": ready_state["histogram"],
            "menubar": ready_state["menubar"],
            "consoleLineCount": len(console_lines),
            "logChecks": {k: len(v) for k, v in log_checks.items()},
            "logSamples": {k: v[:5] for k, v in log_checks.items() if v},
            "upstreamStats": upstream_stats,
            "m25WebGPUStats_frame20": img_stats(last_arr),
            "avg20Frames": {
                "count": len(per_frame),
                "MAE": round(avg_mae, 3),
                "MAE_pct": round(avg_mae / 255.0 * 100.0, 3),
                "MAE_min": round(float(np.min(maes)), 3),
                "MAE_max": round(float(np.max(maes)), 3),
                "MAE_std": round(float(np.std(maes)), 3),
                "RMSE": round(avg_rmse, 3),
                "RMSE_pct": round(avg_rmse / 255.0 * 100.0, 3),
                "RMSE_min": round(float(np.min(rmses)), 3),
                "RMSE_max": round(float(np.max(rmses)), 3),
                "RMSE_std": round(float(np.std(rmses)), 3),
                "targetUnder5Pct": {
                    "MAE_ok": (avg_mae / 255.0 * 100.0) < 5.0,
                    "RMSE_ok": (avg_rmse / 255.0 * 100.0) < 5.0,
                },
            },
            "perFrame": per_frame,
            "sideBySide": str(sbs_path),
        }
        out_json = LOG_DIR / "m25_20frame_report.json"
        out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
    finally:
        if ws:
            ws.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        httpd.shutdown()


if __name__ == "__main__":
    main()
