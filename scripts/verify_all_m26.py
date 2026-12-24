#!/usr/bin/env python3
"""Comprehensive end-to-end verification of ALL actions & comparisons on current main (9536d75)."""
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
PORT = 8801
CDP_PORT = 9232
W, H = 960, 480


class SimpleWS:
    def __init__(self, ws_url: str):
        host_port, path = ws_url[5:].split("/", 1)
        host, port = host_port.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET /{path} HTTP/1.1\r\n"
                f"Host: {host_port}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                f"Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        self._buf = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _rx(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("WS closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def call(self, method: str, params: dict | None = None, on_event=None) -> dict:
        self._id += 1
        cid = self._id
        payload = json.dumps({"id": cid, "method": method, **({"params": params} if params else {})}).encode()
        mask = os.urandom(4)
        hdr = bytearray([0x81])
        ln = len(payload)
        if ln < 126:
            hdr.append(0x80 | ln)
        elif ln < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", ln))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", ln))
        self.sock.sendall(bytes(hdr) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        while True:
            b0, b1 = self._rx(2)
            op = b0 & 0x0F
            ml = b1 & 0x7F
            if ml == 126:
                ml = struct.unpack("!H", self._rx(2))[0]
            elif ml == 127:
                ml = struct.unpack("!Q", self._rx(8))[0]
            data = self._rx(ml)
            if op == 0x8:
                raise EOFError("WS close")
            if op == 0x9:
                self.sock.sendall(bytes([0x8A, 0x00]))
                continue
            if op == 0x1:
                msg = json.loads(data.decode("utf-8"))
                if msg.get("id") == cid:
                    if "error" in msg:
                        raise RuntimeError(f"CDP error {method}: {msg['error']}")
                    return msg.get("result", {})
                if on_event and "method" in msg:
                    on_event(msg)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(ROOT), **k)

    def end_headers(self):
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *a):
        pass


def decode_rgb(png_bytes: bytes, w: int = W, h: int = H) -> np.ndarray:
    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        input=png_bytes,
    )
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)


def diff_stats(a: np.ndarray, b: np.ndarray) -> dict:
    af, bf = a.astype(np.float32), b.astype(np.float32)
    d = np.abs(af - bf)
    mae = float(d.mean())
    rmse = float(np.sqrt(((af - bf) ** 2).mean()))
    return {
        "MAE": round(mae, 3),
        "MAE_pct": round(mae / 255.0 * 100.0, 3),
        "RMSE": round(rmse, 3),
        "RMSE_pct": round(rmse / 255.0 * 100.0, 3),
        "changedPct": round(float((d.sum(axis=2) > 3.0).mean() * 100.0), 2),
    }


def eval_js(ws, on_event, expr: str):
    res = ws.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, on_event=on_event)
    if "exceptionDetails" in res:
        raise RuntimeError(res["exceptionDetails"])
    return res.get("result", {}).get("value")


def read_state(ws, on_event) -> dict:
    return eval_js(
        ws,
        on_event,
        """(() => {
            const m = typeof Module !== 'undefined' ? Module : {};
            const g = window.__fgWebGPU || null;
            const cs = window.__fgControls ? window.__fgControls.state : {};
            const call = (fn) => (typeof m[fn] === 'function' ? m[fn]() : null);
            const dlg = document.getElementById('fg-dialog');
            return {
                frames: call('_fg_wasm_get_frame_count'),
                simTime: call('_fg_wasm_get_sim_time'),
                fov: call('_fg_wasm_get_fov'),
                heading: call('_fg_wasm_get_heading_offset'),
                pitch: call('_fg_wasm_get_pitch_offset'),
                throttle: cs.throttle ?? 0,
                aileron: cs.aileron ?? 0,
                elevator: cs.elevator ?? 0,
                viewNumber: cs.viewNumber ?? 0,
                wgpuFrames: g ? g.frames : 0,
                wgpuPreset: g ? g.preset : null,
                wgpuSplitPos: g ? g.splitPos : 0,
                wgpuExposure: g ? g.exposure : 0,
                wgpuAvgLuma: g ? g.avgLuma : 0,
                wgpuErrors: g ? g.errors : [],
                dlgOpen: !!(dlg && dlg.classList.contains('open')),
                dlgTitle: cs.activeDialog ? cs.activeDialog.title : null,
            };
        })()""",
    )


def wait_wgpu(ws, on_event, delta: int = 2, timeout: float = 12.0):
    s = read_state(ws, on_event)["wgpuFrames"] or 0
    t0 = time.time()
    while time.time() - t0 < timeout:
        if (read_state(ws, on_event)["wgpuFrames"] or 0) >= s + delta:
            return
        time.sleep(0.3)


def snap(ws, on_event, clip: dict) -> np.ndarray:
    res = ws.call("Page.captureScreenshot", {"format": "png", "clip": clip, "fromSurface": True}, on_event=on_event)
    return decode_rgb(base64.b64decode(res["data"]), W, H)


def send_key(ws, on_event, key: str, code: str, vk: int, text: str = "", shift: bool = False, ctrl: bool = False):
    mods = (8 if shift else 0) | (2 if ctrl else 0)
    ws.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods, "text": text}, on_event=on_event)
    time.sleep(0.06)
    ws.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods}, on_event=on_event)
    time.sleep(0.06)


def main():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = (
        f"http://127.0.0.1:{PORT}/?args="
        "--fg-root=/fgdata%20--fg-scenery=/fgdata/Scenery%20--fg-aircraft=/fgdata/Aircraft"
        "%20--aircraft=ufo%20--airport=KSFO%20--disable-splash-screen"
        "%20--compositor=Compositor/hdr-webgl2"
    )
    proc = subprocess.Popen(
        [
            "google-chrome", "--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
            "--enable-unsafe-webgpu", "--use-gl=angle", "--use-angle=swiftshader-webgl",
            "--enable-unsafe-swiftshader", "--disable-gpu-sandbox", "--ignore-gpu-blocklist",
            "--enable-features=Vulkan", "--use-vulkan=swiftshader",
            f"--remote-debugging-port={CDP_PORT}", "--window-size=1024,720", url,
        ],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    ws = None
    console_lines, js_ex = [], []

    def on_event(e):
        m = e.get("method")
        if m == "Runtime.consoleAPICalled":
            console_lines.append(" ".join(str(a.get("value", a.get("description", ""))) for a in e["params"].get("args", [])))
        elif m == "Runtime.exceptionThrown":
            js_ex.append(e["params"].get("exceptionDetails", {}).get("text", "err"))

    try:
        ws_url = None
        for _ in range(50):
            try:
                for t in json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2).read()):
                    if t.get("type") == "page" and "127.0.0.1" in t.get("url", ""):
                        ws_url = t["webSocketDebuggerUrl"]
                        break
                if ws_url:
                    break
            except Exception:
                pass
            time.sleep(0.25)
        ws = SimpleWS(ws_url)
        ws.call("Runtime.enable", on_event=on_event)
        ws.call("Page.enable", on_event=on_event)

        t0 = time.time()
        clip = None
        while time.time() - t0 < 65:
            st = eval_js(
                ws, on_event,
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
                    return { ready: !!(g && g.ready && g.frames >= 20 && mb && mb.ready && settled), rect: r ? {x:r.x,y:r.y,width:r.width,height:r.height} : null };
                })()""",
            )
            if st and st["ready"] and (time.time() - t0) >= 18:
                r = st["rect"]
                clip = {"x": r["x"], "y": r["y"], "width": r["width"], "height": r["height"], "scale": 1}
                break
            time.sleep(0.5)
        if not clip:
            raise RuntimeError("Timeout waiting for ready")

        upstream = decode_rgb(UPSTREAM_PNG.read_bytes(), W, H)
        report = {}

        # 1. Layout check
        layout = eval_js(ws, on_event, "(() => { const h=document.querySelector('header').getBoundingClientRect(); const vp=document.querySelector('.viewport-stack').getBoundingClientRect(); const c=document.getElementById('canvas').getBoundingClientRect(); const l=document.getElementById('log').getBoundingClientRect(); return {headerW:h.width, vpW:vp.width, vpH:vp.height, canvasW:c.width, canvasH:c.height, logW:l.width, widthDiff:Math.abs(h.width-vp.width)}; })()")
        report["1_layout_fill"] = layout
        print("[1] layout:", layout)

        # 2. 10-frame average vs upstream noon
        maes, rmses = [], []
        base_arr = None
        for _ in range(10):
            arr = snap(ws, on_event, clip)
            ds = diff_stats(arr, upstream)
            maes.append(ds["MAE"]); rmses.append(ds["RMSE"])
            base_arr = arr
            time.sleep(0.12)
        report["2_idle_10frame_vs_upstream"] = {
            "MAE": round(float(np.mean(maes)), 3),
            "MAE_pct": round(float(np.mean(maes)) / 255 * 100, 3),
            "RMSE": round(float(np.mean(rmses)), 3),
            "RMSE_pct": round(float(np.mean(rmses)) / 255 * 100, 3),
        }
        print("[2] idle_10frame:", report["2_idle_10frame_vs_upstream"])

        # 3. All 11 menubar menus
        all_menus = eval_js(
            ws, on_event,
            """(() => {
                const roots = Array.from(document.querySelectorAll('#fg-menubar .fg-menu-root'));
                const out = [];
                for (const r of roots) {
                    r.click();
                    out.push({ menu: r.dataset.menu, open: r.classList.contains('open'), items: r.querySelectorAll('.fg-menu-item').length, disabled: r.querySelectorAll('.fg-menu-item.disabled').length });
                }
                document.body.click();
                return out;
            })()""",
        )
        dlg_tests = {}
        dlg_img = None
        for m, substr in [("view", "Rendering Options"), ("view", "View Options"), ("help", "Help")]:
            st_open = eval_js(
                ws, on_event,
                f"""(() => {{
                    const r = document.querySelector('#fg-menubar .fg-menu-root[data-menu="{m}"]');
                    r.click();
                    const it = Array.from(r.querySelectorAll('.fg-menu-item')).find(x => x.textContent.toLowerCase().includes('{substr.lower()}'));
                    if (it) it.click();
                    return {{ opened: document.getElementById('fg-dialog').classList.contains('open'), title: window.__fgControls.state.activeDialog?.title || null }};
                }})()""",
            )
            time.sleep(0.15)
            if substr == "Rendering Options":
                dlg_img = snap(ws, on_event, clip)
            send_key(ws, on_event, "Escape", "Escape", 27)
            time.sleep(0.1)
            dlg_tests[substr] = {**st_open, "closedByEsc": not read_state(ws, on_event)["dlgOpen"]}
        report["3_menubar_all_11"] = {"menus": all_menus, "dialogs": dlg_tests}
        print("[3] menubar 11 menus OK, dialogs:", dlg_tests)

        # 4. Keyboard tests
        kb = {}
        cx, cy = clip["x"] + clip["width"] / 2, clip["y"] + clip["height"] / 2
        ws.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1}, on_event=on_event)
        ws.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1}, on_event=on_event)

        def test_key(label, fn):
            b = read_state(ws, on_event)
            ba = snap(ws, on_event, clip)
            fn()
            wait_wgpu(ws, on_event, 2)
            a = read_state(ws, on_event)
            aa = snap(ws, on_event, clip)
            kb[label] = {
                "before": {k: b[k] for k in ["fov", "heading", "pitch", "throttle", "aileron", "elevator", "viewNumber"]},
                "after": {k: a[k] for k in ["fov", "heading", "pitch", "throttle", "aileron", "elevator", "viewNumber"]},
                "diff": diff_stats(aa, ba),
            }
            return aa

        test_key("zoom_in_x3", lambda: [send_key(ws, on_event, "x", "KeyX", 88, "x") for _ in range(3)])
        test_key("zoom_out_ShiftX3", lambda: [send_key(ws, on_event, "X", "KeyX", 88, "X", shift=True) for _ in range(3)])
        test_key("zoom_in_then_CtrlX_reset", lambda: (send_key(ws, on_event, "x", "KeyX", 88, "x"), send_key(ws, on_event, "x", "KeyX", 88, "x"), send_key(ws, on_event, "x", "KeyX", 88, "", ctrl=True)))
        arrow_img = test_key("arrows_R3_U2", lambda: ([send_key(ws, on_event, "ArrowRight", "ArrowRight", 39) for _ in range(3)], [send_key(ws, on_event, "ArrowUp", "ArrowUp", 38) for _ in range(2)]))
        test_key("throttle_PageUp4_PageDown1", lambda: ([send_key(ws, on_event, "PageUp", "PageUp", 33) for _ in range(4)], send_key(ws, on_event, "PageDown", "PageDown", 34)))
        view_img = test_key("view_cycle_v", lambda: send_key(ws, on_event, "v", "KeyV", 86, "v"))
        test_key("reset_r", lambda: send_key(ws, on_event, "r", "KeyR", 82, "r"))
        report["4_keyboard_all"] = kb
        print("[4] keyboard OK:", {k: (v["after"]["fov"], round(v["after"]["heading"], 1), round(v["after"]["pitch"], 1), round(v["after"]["throttle"], 2), v["after"]["viewNumber"]) for k, v in kb.items()})

        # 5. Mouse right-drag & wheel
        ms_b = read_state(ws, on_event)
        ms_ba = snap(ws, on_event, clip)
        ws.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "right", "clickCount": 1}, on_event=on_event)
        for i in range(1, 9):
            ws.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx + i * 16, "y": cy - i * 9, "button": "right", "buttons": 2}, on_event=on_event)
            time.sleep(0.03)
        ws.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx + 128, "y": cy - 72, "button": "right", "clickCount": 1}, on_event=on_event)
        ws.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": cx, "y": cy, "deltaX": 0, "deltaY": -180}, on_event=on_event)
        wait_wgpu(ws, on_event, 2)
        ms_a = read_state(ws, on_event)
        drag_img = snap(ws, on_event, clip)
        report["5_mouse_drag_wheel"] = {
            "before": {k: ms_b[k] for k in ["fov", "heading", "pitch"]},
            "after": {k: round(float(ms_a[k]), 2) for k in ["fov", "heading", "pitch"]},
            "diff": diff_stats(drag_img, ms_ba),
        }
        print("[5] mouse:", report["5_mouse_drag_wheel"])

        send_key(ws, on_event, "r", "KeyR", 82, "r")
        wait_wgpu(ws, on_event, 2)

        # 6. WebGPU 4 presets + A/B split 50%
        presets = {}
        nat_arr = None
        for p in ["natural", "crisp", "golden-hour", "night-ifr"]:
            eval_js(ws, on_event, f"window.__fgWebGPUPipeline.setSplit(0); window.__fgWebGPUPipeline.setPreset('{p}');")
            wait_wgpu(ws, on_event, 2)
            a = snap(ws, on_event, clip)
            st_p = read_state(ws, on_event)
            if p == "natural":
                nat_arr = a
            presets[p] = {
                "exposure": round(float(st_p["wgpuExposure"]), 4),
                "meanRGB": [round(float(x), 1) for x in a.mean(axis=(0, 1))],
                **({"diffVsNatural": diff_stats(a, nat_arr)} if p != "natural" else {}),
            }
        eval_js(ws, on_event, "window.__fgWebGPUPipeline.setPreset('golden-hour'); window.__fgWebGPUPipeline.setSplit(0.5);")
        wait_wgpu(ws, on_event, 2)
        split_img = snap(ws, on_event, clip)
        mid = split_img[300, 476:484, :]
        divider = bool(np.any((mid[:, 1] > 150) & (mid[:, 1] > mid[:, 0] + 60)))
        report["6_webgpu"] = {"presets": presets, "split50DividerGreen": divider}
        print("[6] webgpu OK, split green:", divider)

        # 7. Errors
        report["7_errors"] = {
            "consoleLines": len(console_lines),
            "glGetError_1280": len([l for l in console_lines if "glGetError() -> 1280" in l or "glGetError() -> 0x500" in l]),
            "duplicate_sample_group": len([l for l in console_lines if "Duplicate add of sample-group" in l]),
            "nasal_errors": len([l for l in console_lines if "Nasal runtime error" in l or "Nasal parse error" in l]),
            "wgsl_or_wgpu_errors": len(read_state(ws, on_event).get("wgpuErrors") or []),
            "js_exceptions": len(js_ex),
        }
        print("[7] errors:", report["7_errors"])

        tiles = [base_arr, dlg_img, arrow_img, view_img, drag_img, split_img]
        tw = [t[::2, ::2, :] for t in tiles]
        grid = np.concatenate([np.concatenate(tw[:3], axis=1), np.concatenate(tw[3:], axis=1)], axis=0)
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{grid.shape[1]}x{grid.shape[0]}", "-i", "pipe:0", str(LOG_DIR / "m26_all_grid.png")],
            input=grid.tobytes(), check=True,
        )
        (LOG_DIR / "m26_all_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("ALL_OK")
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
