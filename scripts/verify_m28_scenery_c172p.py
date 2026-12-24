#!/usr/bin/env python3
"""M28 live Chrome verification: real KSFO Scenery/Objects + Models/Airport + c172p 3D model assets + HUD + Cockpit."""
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

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/plain", ".wgsl")
mimetypes.add_type("text/plain", ".stg")
mimetypes.add_type("text/plain", ".ac")
mimetypes.add_type("image/x-rgb", ".rgb")

REPO = Path("/workspace/flightgear-wasm")
ROOT = REPO / "web"
LOG_DIR = REPO / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
PORT = 8812
CDP_PORT = 9244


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
        self.extra = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _recv_exact(self, n: int) -> bytes:
        while len(self.extra) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("ws closed")
            self.extra += chunk
        out, self.extra = self.extra[:n], self.extra[n:]
        return out

    def recv_json(self):
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            payload = self._recv_exact(length)
            if opcode == 0x8:
                raise EOFError("ws close frame")
            if opcode == 0x9:
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode == 0x1:
                return json.loads(payload.decode("utf-8", errors="replace"))

    def _send_frame(self, payload: bytes, opcode: int = 0x1):
        mask = os.urandom(4)
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def call(self, method: str, params=None, timeout: float = 45.0):
        self._id += 1
        cid = self._id
        self._send_frame(json.dumps({"id": cid, "method": method, "params": params or {}}).encode())
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self.recv_json()
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})
        raise TimeoutError(f"CDP {method} timeout")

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


def cdp_eval(ws: SimpleWS, expr: str):
    res = ws.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
    if "exceptionDetails" in res:
        raise RuntimeError(f"JS error: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


def screenshot(ws: SimpleWS, out_path: Path):
    res = ws.call("Page.captureScreenshot", {"format": "png"})
    out_path.write_bytes(base64.b64decode(res["data"]))


def press_key(ws: SimpleWS, key: str, code: str):
    ws.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "code": code, "text": key})
    ws.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code})


def main():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    chrome_cmd = [
        "/usr/bin/google-chrome",
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu-sandbox",
        "--use-gl=angle",
        "--use-angle=swiftshader-webgl",
        "--enable-webgl",
        "--enable-unsafe-swiftshader",
        "--enable-unsafe-webgpu",
        "--ignore-gpu-blocklist",
        "--window-size=1280,760",
        f"--remote-debugging-port={CDP_PORT}",
        f"http://127.0.0.1:{PORT}/",
    ]
    proc = subprocess.Popen(chrome_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ws = None
    try:
        target = None
        for _ in range(40):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2).read())
                for t in tabs:
                    if t.get("type") == "page" and t.get("url", "").startswith(f"http://127.0.0.1:{PORT}"):
                        target = t
                        break
                if target:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if not target:
            raise RuntimeError("Chrome CDP target not found")

        ws = SimpleWS(target["webSocketDebuggerUrl"])
        ws.call("Runtime.enable")
        ws.call("Page.enable")

        # Wait up to 90s for runtime initialized + minimal FGData ready + several frames
        ready = False
        for i in range(90):
            time.sleep(1.0)
            st = cdp_eval(
                ws,
                """(() => {
                    const log = document.getElementById('log')?.innerText || '';
                    const badge = document.getElementById('status-badge')?.textContent || '';
                    const ready = log.includes('minimal FGData subset ready');
                    const err = log.includes('FGData preload failed');
                    const frames = (window.Module && window.Module._fg_wasm_get_prop_double) ? 1 : 0;
                    return { ready, err, badge, frames, logLen: log.length };
                })()""",
            )
            if i % 10 == 0 or st["ready"] or st["err"]:
                print(f"[{i:02d}s] badge={st['badge']!r} ready={st['ready']} err={st['err']} wasm={st['frames']} logLen={st['logLen']}")
            if st["err"]:
                break
            if st["ready"] and st["frames"]:
                ready = True
                break

        # Let it render several frames
        time.sleep(10.0)

        # Collect detailed log metrics
        stats = cdp_eval(
            ws,
            """(() => {
                const log = document.getElementById('log')?.innerText || '';
                const lines = log.split('\\n');
                const mountedKsfo = lines.filter(l => l.includes('mounted /fgdata/Scenery/Objects/w130n30/w123n37/')).length;
                const mountedC172 = lines.filter(l => l.includes('mounted /fgdata/Aircraft/c172p/Models/')).length;
                const mountedAirport = lines.filter(l => l.includes('mounted /fgdata/Models/Airport/')).length;
                const mountedTex = lines.filter(l => l.includes('mounted /fgdata/Textures/')).length;
                const mountedHuds = lines.filter(l => l.includes('mounted /fgdata/Huds/')).length;
                const totalMounted = lines.filter(l => l.includes('mounted /fgdata/')).length;
                const preloadFailed = lines.filter(l => l.includes('FGData preload failed'));
                const gl1280 = lines.filter(l => l.includes('1280') && l.includes('gl')).length;
                const dupSample = lines.filter(l => l.includes('Duplicate add of sample-group')).length;
                const nasalErr = lines.filter(l => /Nasal runtime error|Nasal parse error/i.test(l));
                const webgpuErr = lines.filter(l => /webgpu.*error|wgsl.*error|shader.*error/i.test(l));
                const acHits = lines.filter(l => /KSFO_.*\\.ac|c172-common\\.ac|942050\\.stg|papi4\\.ac|ils\\.ac|AC3D|ObjectStatic|SGReaderWriterBTG/i.test(l)).slice(-40);
                const errLines = lines.filter(l => /\\[stderr\\].*(error|fail|missing|cannot|unable)/i.test(l)).slice(-30);
                const c = document.getElementById('canvas');
                const w = document.getElementById('canvas-wgpu');
                const gl = window.Module?.ctx;
                const vp = gl ? Array.from(gl.getParameter(gl.VIEWPORT)) : null;
                const dims = {
                    cAttr: c ? [c.width, c.height] : null,
                    cRect: c ? [Math.round(c.getBoundingClientRect().width), Math.round(c.getBoundingClientRect().height)] : null,
                    wAttr: w ? [w.width, w.height] : null,
                    wRect: w ? [Math.round(w.getBoundingClientRect().width), Math.round(w.getBoundingClientRect().height)] : null,
                    wDisplay: w ? getComputedStyle(w).display : null,
                    glViewport: vp,
                };
                return {
                    totalMounted, mountedKsfo, mountedC172, mountedAirport, mountedTex, mountedHuds,
                    preloadFailed, gl1280, dupSample,
                    nasalErrCount: nasalErr.length, nasalErr: nasalErr.slice(0, 10),
                    webgpuErrCount: webgpuErr.length, webgpuErr: webgpuErr.slice(0, 10),
                    acHits, errLines, dims,
                };
            })()""",
        )

        # Shot 1: Default KSFO view
        p1 = LOG_DIR / "m28_ksfo_default.png"
        screenshot(ws, p1)

        # Shot 2: Turn on HUD (h) and Cockpit (c)
        press_key(ws, "h", "KeyH")
        time.sleep(0.5)
        press_key(ws, "c", "KeyC")
        time.sleep(2.5)
        p2 = LOG_DIR / "m28_ksfo_hud_cockpit.png"
        screenshot(ws, p2)

        # Shot 3: Move camera / position closer to KSFO terminal complex via WASM props
        pos_info = cdp_eval(
            ws,
            """(() => {
                const M = window.Module;
                if (!M || !M.ccall) return { ok: false };
                try {
                    const get = (p) => M.ccall('fg_wasm_get_prop_double', 'number', ['string'], [p]);
                    const set = (p, v) => M.ccall('fg_wasm_set_prop_double', null, ['string', 'number'], [p, v]);
                    const before = {
                        lat: get('/position/latitude-deg'),
                        lon: get('/position/longitude-deg'),
                        alt: get('/position/altitude-ft'),
                        hdg: get('/orientation/heading-deg'),
                    };
                    // Move slightly toward KSFO terminals (west-southwest) at 450ft looking toward terminals
                    set('/position/latitude-deg', 37.6190);
                    set('/position/longitude-deg', -122.3820);
                    set('/position/altitude-ft', 450.0);
                    set('/orientation/heading-deg', 215.0);
                    set('/orientation/pitch-deg', -12.0);
                    if (M._fg_wasm_set_camera_view) {
                        M._fg_wasm_set_camera_view(0.0, 0.0, 0.0);
                    }
                    const after = {
                        lat: get('/position/latitude-deg'),
                        lon: get('/position/longitude-deg'),
                        alt: get('/position/altitude-ft'),
                        hdg: get('/orientation/heading-deg'),
                    };
                    return { ok: true, before, after };
                } catch (e) {
                    return { ok: false, err: String(e) };
                }
            })()""",
        )
        time.sleep(5.0)
        p3 = LOG_DIR / "m28_ksfo_terminals.png"
        screenshot(ws, p3)

        report = {"ready": ready, "stats": stats, "pos_info": pos_info}
        (LOG_DIR / "m28_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))

        # Build 3-panel contact sheet using PIL if available
        try:
            from PIL import Image
            imgs = [Image.open(p).convert("RGB").resize((640, 380)) for p in (p1, p2, p3)]
            sheet = Image.new("RGB", (640 * 3, 380))
            for idx, im in enumerate(imgs):
                sheet.paste(im, (idx * 640, 0))
            sheet.save(LOG_DIR / "m28_grid.png")
            print(f"Saved grid to {LOG_DIR / 'm28_grid.png'}")
        except Exception as e:
            print(f"Grid skipped: {e}")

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
