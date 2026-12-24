#!/usr/bin/env python3
"""M26 comprehensive interactive controls & operations test against real headless Chrome 159:
1. Initial boot & idle frame vs upstream FlightGear 2024.1.8 noon screenshot
2. Top menu bar (#fg-menubar) interactions: open File / View / UFO dropdowns, click item, verify close & log
3. Real CDP keyboard inputs: x/X (FOV zoom), v (view cycle), Arrow keys (heading/pitch), PageUp/PageDown (throttle)
4. Real CDP mouse interactions: right-button drag on canvas, mouse wheel zoom
5. Direct WASM property/camera hooks: _fg_wasm_set_camera_view, _fg_wasm_get_heading_offset, _fg_wasm_get_pitch_offset, _fg_wasm_get_fov
6. WebGPU pipeline live controls: 4 HDR presets (natural/crisp/golden-hour/night-ifr) + A/B split compare (0.5)
7. Error check across all actions (glGetError 1280, Duplicate sample-group, Nasal, WebGPU/WGSL, JS exceptions)

Outputs:
- logs/m26_controls_report.json
- logs/m26_controls_grid.png (3x2 visual contact sheet of live captured states)
"""
import base64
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
PORT = 8798
CDP_PORT = 9230
W, H = 960, 480


class SimpleWS:
    def __init__(self, ws_url: str):
        assert ws_url.startswith("ws://")
        host_port, path = ws_url[5:].split("/", 1)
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


def decode_png_rgb(png_bytes: bytes, w: int = W, h: int = H) -> np.ndarray:
    raw = subprocess.check_output(
        [
            "ffmpeg", "-v", "error", "-i", "pipe:0",
            "-vf", f"scale={w}:{h}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        input=png_bytes,
    )
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)


def img_metrics(arr: np.ndarray) -> dict:
    f = arr.astype(np.float32)
    luma = 0.2126 * f[:, :, 0] + 0.7152 * f[:, :, 1] + 0.0722 * f[:, :, 2]
    mx = f.max(axis=2)
    mn = f.min(axis=2)
    sat = np.divide(mx - mn, mx, out=np.zeros_like(mx), where=mx > 1e-3) * 100.0
    return {
        "meanRGB": [round(float(x), 1) for x in f.mean(axis=(0, 1))],
        "meanLuma": round(float(luma.mean()), 2),
        "stdLuma": round(float(luma.std()), 2),
        "saturationPct": round(float(sat.mean()), 2),
        "clippedWhitePct": round(float((mx >= 254).mean() * 100.0), 2),
    }


def diff_stats(a: np.ndarray, b: np.ndarray) -> dict:
    d = np.abs(a.astype(np.float32) - b.astype(np.float32))
    changed = (d.sum(axis=2) > 3.0).mean() * 100.0
    mae = float(d.mean())
    rmse = float(np.sqrt(((a.astype(np.float32) - b.astype(np.float32)) ** 2).mean()))
    return {
        "MAE": round(mae, 3),
        "MAE_pct": round(mae / 255.0 * 100.0, 3),
        "RMSE": round(rmse, 3),
        "RMSE_pct": round(rmse / 255.0 * 100.0, 3),
        "changedPixelsPct": round(float(changed), 2),
    }


def eval_js(ws, on_event, expr: str):
    res = ws.call(
        "Runtime.evaluate",
        {"expression": expr, "returnByValue": True, "awaitPromise": True},
        on_event=on_event,
    )
    if "exceptionDetails" in res:
        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


def read_telemetry(ws, on_event) -> dict:
    return eval_js(
        ws,
        on_event,
        """(() => {
            const m = typeof Module !== 'undefined' ? Module : {};
            const g = window.__fgWebGPU || null;
            const call = (fn, ...args) => (typeof m[fn] === 'function' ? m[fn](...args) : null);
            const openMenu = document.querySelector('#fg-menubar .fg-menu-root.open');
            return {
                frames: call('_fg_wasm_get_frame_count'),
                avgFrameMs: call('_fg_wasm_get_avg_frame_ms'),
                lastFrameMs: call('_fg_wasm_get_last_frame_ms'),
                simTime: call('_fg_wasm_get_sim_time'),
                sceneryLoaded: call('_fg_wasm_get_scenery_loaded'),
                fov: call('_fg_wasm_get_fov'),
                headingOffset: call('_fg_wasm_get_heading_offset'),
                pitchOffset: call('_fg_wasm_get_pitch_offset'),
                wgpuFrames: g ? g.frames : 0,
                wgpuPreset: g ? g.preset : null,
                wgpuSplitPos: g ? g.splitPos : 0,
                wgpuExposure: g ? g.exposure : 0,
                wgpuAvgLuma: g ? g.avgLuma : 0,
                wgpuErrors: g ? g.errors : [],
                openMenu: openMenu ? openMenu.dataset.menu : null,
            };
        })()""",
    )


def wait_wgpu_frames(ws, on_event, min_delta: int = 3, timeout: float = 12.0):
    start_f = (read_telemetry(ws, on_event).get("wgpuFrames") or 0)
    t0 = time.time()
    while time.time() - t0 < timeout:
        cur_f = (read_telemetry(ws, on_event).get("wgpuFrames") or 0)
        if cur_f >= start_f + min_delta:
            return cur_f
        time.sleep(0.35)
    return read_telemetry(ws, on_event).get("wgpuFrames") or 0


def capture_viewport(ws, on_event, clip: dict) -> np.ndarray:
    shot = ws.call(
        "Page.captureScreenshot",
        {"format": "png", "clip": clip, "fromSurface": True},
        on_event=on_event,
    )
    return decode_png_rgb(base64.b64decode(shot["data"]), W, H)


def send_key(ws, on_event, key: str, code: str, vk: int, text: str = "", shift: bool = False):
    mods = 8 if False else (8 if False else 0)
    if shift:
        mods = 8  # Shift modifier in CDP is 8
    ws.call(
        "Input.dispatchKeyEvent",
        {"type": "keyDown", "key": key, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods, "text": text},
        on_event=on_event,
    )
    time.sleep(0.08)
    ws.call(
        "Input.dispatchKeyEvent",
        {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods},
        on_event=on_event,
    )
    time.sleep(0.08)


def main():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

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
    js_exceptions = []

    def on_event(evt):
        m = evt.get("method")
        if m == "Runtime.consoleAPICalled":
            args = evt.get("params", {}).get("args", [])
            console_lines.append(" ".join(str(a.get("value", a.get("description", ""))) for a in args))
        elif m == "Runtime.exceptionThrown":
            js_exceptions.append(evt.get("params", {}).get("exceptionDetails", {}).get("text", "unknown"))

    try:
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

        # Wait for full boot + settled grey-green ground
        t0 = time.time()
        clip = None
        while time.time() - t0 < 65:
            st = eval_js(
                ws,
                on_event,
                """(() => {
                    const g = window.__fgWebGPU || null;
                    const mb = window.__fgMenuBar || null;
                    const vp = document.querySelector('.viewport-stack');
                    const r = vp ? vp.getBoundingClientRect() : null;
                    let settled = false;
                    try {
                        const wc = document.getElementById('canvas-wgpu');
                        const c = wc ? wc.getContext('2d') : null;
                        if (c && wc.width > 0) {
                            const px = c.getImageData(wc.width >> 1, Math.floor(wc.height * 0.78), 1, 1).data;
                            settled = (px[0] > 50 && Math.abs(px[2] - px[0]) < 25);
                        }
                    } catch (e) {}
                    return {
                        ready: !!(g && g.ready && g.frames >= 20 && mb && mb.ready && settled),
                        rect: r ? { x: r.x, y: r.y, width: r.width, height: r.height } : null,
                    };
                })()""",
            )
            if st and st.get("ready") and (time.time() - t0) >= 18:
                r = st["rect"]
                clip = {"x": r["x"], "y": r["y"], "width": r["width"], "height": r["height"], "scale": 1}
                break
            time.sleep(0.5)
        if not clip:
            raise RuntimeError("Timed out waiting for FlightGear WASM + WebGPU ready")

        upstream_arr = decode_png_rgb(UPSTREAM_PNG.read_bytes(), W, H)
        results = {}

        # --- 1. Baseline idle state ---
        base_tel = read_telemetry(ws, on_event)
        base_arr = capture_viewport(ws, on_event, clip)
        results["1_initial_idle"] = {
            "telemetry": base_tel,
            "imageMetrics": img_metrics(base_arr),
            "vsUpstreamNoon": diff_stats(base_arr, upstream_arr),
        }
        print("[1/7] initial_idle OK:", results["1_initial_idle"]["vsUpstreamNoon"])

        # --- 2. Menu bar (#fg-menubar) interactions ---
        menu_results = {}
        for mname in ["file", "view", "ufo"]:
            info = eval_js(
                ws,
                on_event,
                f"""(() => {{
                    const el = document.querySelector('#fg-menubar .fg-menu-root[data-menu="{mname}"]');
                    if (!el) return null;
                    el.click();
                    const isOpen = el.classList.contains('open');
                    const items = Array.from(el.querySelectorAll('.fg-menu-item')).map(i => ({{
                        text: i.textContent.trim(),
                        disabled: i.classList.contains('disabled'),
                    }}));
                    return {{ isOpen, itemCount: items.length, sampleItems: items.slice(0, 6) }};
                }})()""",
            )
            time.sleep(0.25)
            shot_arr = capture_viewport(ws, on_event, clip)
            menu_results[mname] = {
                "dropdown": info,
                "diffVsBase": diff_stats(shot_arr, base_arr),
            }
            if mname == "file":
                menu_file_arr = shot_arr
        # Click first enabled item in UFO menu & confirm menu closes
        close_check = eval_js(
            ws,
            on_event,
            """(() => {
                const it = document.querySelector('#fg-menubar .fg-menu-root[data-menu="ufo"] .fg-menu-item:not(.disabled)');
                if (!it) return null;
                it.click();
                return { clicked: it.textContent.trim(), anyOpenAfter: !!document.querySelector('#fg-menubar .fg-menu-root.open') };
            })()""",
        )
        time.sleep(0.2)
        results["2_menubar_actions"] = {"menus": menu_results, "itemClickAndClose": close_check}
        print("[2/7] menubar_actions OK:", {k: v["dropdown"]["itemCount"] for k, v in menu_results.items()}, close_check)

        # --- 3. Real CDP keyboard inputs ---
        kb_before = read_telemetry(ws, on_event)
        kb_before_arr = capture_viewport(ws, on_event, clip)
        # Focus canvas first
        cx, cy = clip["x"] + clip["width"] / 2, clip["y"] + clip["height"] / 2
        ws.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1}, on_event=on_event)
        ws.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1}, on_event=on_event)
        # Send x (zoom in) x3, ArrowRight x3, ArrowUp x2, PageUp x2
        for _ in range(3):
            send_key(ws, on_event, "x", "KeyX", 88, "x")
        for _ in range(3):
            send_key(ws, on_event, "ArrowRight", "ArrowRight", 39)
        for _ in range(2):
            send_key(ws, on_event, "ArrowUp", "ArrowUp", 38)
        for _ in range(2):
            send_key(ws, on_event, "PageUp", "PageUp", 33)
        # Reset FOV zoom back with Shift+X x3 later? First measure delta!
        wait_wgpu_frames(ws, on_event, 2)
        kb_after = read_telemetry(ws, on_event)
        kb_after_arr = capture_viewport(ws, on_event, clip)
        results["3_keyboard_inputs"] = {
            "keysSent": ["x (x3)", "ArrowRight (x3)", "ArrowUp (x2)", "PageUp (x2)"],
            "before": {k: kb_before[k] for k in ["fov", "headingOffset", "pitchOffset", "simTime", "frames"]},
            "after": {k: kb_after[k] for k in ["fov", "headingOffset", "pitchOffset", "simTime", "frames"]},
            "pixelDiff": diff_stats(kb_after_arr, kb_before_arr),
        }
        print("[3/7] keyboard_inputs OK:", results["3_keyboard_inputs"]["pixelDiff"])

        # --- 4. Real CDP mouse drag (right button) & wheel zoom ---
        ms_before = read_telemetry(ws, on_event)
        ms_before_arr = capture_viewport(ws, on_event, clip)
        ws.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "right", "clickCount": 1}, on_event=on_event)
        for step in range(1, 9):
            ws.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx + step * 18, "y": cy - step * 10, "button": "right", "buttons": 2}, on_event=on_event)
            time.sleep(0.04)
        ws.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx + 144, "y": cy - 80, "button": "right", "clickCount": 1}, on_event=on_event)
        ws.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": cx, "y": cy, "deltaX": 0, "deltaY": -180}, on_event=on_event)
        wait_wgpu_frames(ws, on_event, 2)
        ms_after = read_telemetry(ws, on_event)
        ms_after_arr = capture_viewport(ws, on_event, clip)
        results["4_mouse_drag_and_wheel"] = {
            "before": {k: ms_before[k] for k in ["fov", "headingOffset", "pitchOffset"]},
            "after": {k: ms_after[k] for k in ["fov", "headingOffset", "pitchOffset"]},
            "pixelDiff": diff_stats(ms_after_arr, ms_before_arr),
        }
        print("[4/7] mouse_drag_and_wheel OK:", results["4_mouse_drag_and_wheel"]["after"], results["4_mouse_drag_and_wheel"]["pixelDiff"])

        # --- 5. Direct WASM camera API (_fg_wasm_set_camera_view) ---
        cam_before = read_telemetry(ws, on_event)
        eval_js(ws, on_event, "Module._fg_wasm_set_camera_view(65.0, 22.0, 50.0)")
        wait_wgpu_frames(ws, on_event, 2)
        cam_after = read_telemetry(ws, on_event)
        cam_after_arr = capture_viewport(ws, on_event, clip)
        results["5_wasm_camera_api"] = {
            "requested": {"headingOffset": 65.0, "pitchOffset": 22.0, "fov": 50.0},
            "before": {k: cam_before[k] for k in ["fov", "headingOffset", "pitchOffset"]},
            "after": {k: cam_after[k] for k in ["fov", "headingOffset", "pitchOffset"]},
            "pixelDiffVsBase": diff_stats(cam_after_arr, base_arr),
        }
        print("[5/7] wasm_camera_api OK:", results["5_wasm_camera_api"]["after"], results["5_wasm_camera_api"]["pixelDiffVsBase"])
        # Restore camera back to level
        eval_js(ws, on_event, "Module._fg_wasm_set_camera_view(0.0, 0.0, 55.0)")
        wait_wgpu_frames(ws, on_event, 2)

        # --- 6. WebGPU live HDR presets & A/B split compare ---
        preset_results = {}
        preset_imgs = {}
        for pname in ["natural", "crisp", "golden-hour", "night-ifr"]:
            eval_js(ws, on_event, f"window.__fgWebGPUPipeline.setSplit(0.0); window.__fgWebGPUPipeline.setPreset('{pname}');")
            wait_wgpu_frames(ws, on_event, 2)
            tel = read_telemetry(ws, on_event)
            arr = capture_viewport(ws, on_event, clip)
            preset_imgs[pname] = arr
            entry = {
                "preset": tel["wgpuPreset"],
                "exposure": round(float(tel["wgpuExposure"] or 0), 4),
                "avgLumaGPU": round(float(tel["wgpuAvgLuma"] or 0), 4),
                "imageMetrics": img_metrics(arr),
            }
            if pname != "natural":
                entry["diffVsNatural"] = diff_stats(arr, preset_imgs["natural"])
            preset_results[pname] = entry
            print(f"[6/7] preset '{pname}' OK:", entry["imageMetrics"])

        # A/B split screen compare (golden-hour right vs raw WebGL2 left)
        eval_js(ws, on_event, "window.__fgWebGPUPipeline.setPreset('golden-hour'); window.__fgWebGPUPipeline.setSplit(0.5);")
        wait_wgpu_frames(ws, on_event, 2)
        split_arr = capture_viewport(ws, on_event, clip)
        # Check crisp green divider line around x=480 (mid row 300)
        mid_strip = split_arr[300, 476:484, :]
        divider_found = bool(np.any((mid_strip[:, 1] > 150) & (mid_strip[:, 1] > mid_strip[:, 0] + 60)))
        results["6_webgpu_controls"] = {
            "presets": preset_results,
            "splitCompare50Pct": {
                "dividerGreenDetected": divider_found,
                "leftMeanRGB": [round(float(x), 1) for x in split_arr[40:, :475].mean(axis=(0, 1))],
                "rightMeanRGB": [round(float(x), 1) for x in split_arr[40:, 485:].mean(axis=(0, 1))],
            },
        }
        print("[6/7] split compare OK:", results["6_webgpu_controls"]["splitCompare50Pct"])

        # Restore natural preset
        eval_js(ws, on_event, "window.__fgWebGPUPipeline.setSplit(0.0); window.__fgWebGPUPipeline.setPreset('natural');")
        wait_wgpu_frames(ws, on_event, 1)

        # --- 7. Error checks across the entire session ---
        log_checks = {
            "glGetError_1280": len([l for l in console_lines if "glGetError() -> 1280" in l or "glGetError() -> 0x500" in l]),
            "duplicate_sample_group": len([l for l in console_lines if "Duplicate add of sample-group" in l]),
            "nasal_errors": len([l for l in console_lines if "Nasal runtime error" in l or "Nasal parse error" in l]),
            "wgsl_or_wgpu_errors": len(read_telemetry(ws, on_event).get("wgpuErrors") or []),
            "js_exceptions": len(js_exceptions),
            "menubar_click_logs": [l for l in console_lines if "[menubar]" in l],
        }
        results["7_session_log_checks"] = log_checks
        results["consoleLineCount"] = len(console_lines)

        # Build 3x2 visual contact sheet (scaled to 480x240 per tile -> 1440x480)
        tiles = [
            base_arr,
            menu_file_arr,
            cam_after_arr,
            preset_imgs["golden-hour"],
            preset_imgs["night-ifr"],
            split_arr,
        ]
        # Downscale each tile cleanly with stride 2 (480x240)
        tw = [t[::2, ::2, :] for t in tiles]
        row1 = np.concatenate(tw[0:3], axis=1)
        row2 = np.concatenate(tw[3:6], axis=1)
        grid = np.concatenate([row1, row2], axis=0)
        grid_path = LOG_DIR / "m26_controls_grid.png"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{grid.shape[1]}x{grid.shape[0]}", "-i", "pipe:0",
                str(grid_path),
            ],
            input=grid.tobytes(),
            check=True,
        )

        out_json = LOG_DIR / "m26_controls_report.json"
        out_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(json.dumps(results, indent=2))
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
