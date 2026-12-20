#!/usr/bin/env python3
"""
Cross-Platform Wireless E-ink Secondary Monitor Server (Windows + macOS).

- Port 18770 (HTTP/1.1): Long-poll dirty-rect E-ink PNG stream + 90% whole-page turn + display control
- Port 18771 (UDP): Zero-config LAN discovery beacon so Haier TopSir H9 auto-discovers Windows & Mac hosts!
- Strictly display-only (no cursor hijacking); only accepts discrete 90% page turns (/page).
"""

import argparse
import json
import os
import platform
import signal
import socket
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from backends import create_backend
from eink_pipeline import EinkDisplayEngine

DEFAULT_HTTP_PORT = 18770
DISCOVERY_UDP_PORT = 18771


def get_lan_ip() -> str:
    """Return real router LAN IPv4 (skipping Clash TUN 198.18.*, Hyper-V, WSL, loopback)."""
    candidates = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                continue
            candidates.append(ip)
    except Exception:
        pass

    # On Windows/macOS also probe non-virtual interfaces cleanly
    def _score(ip: str) -> int:
        if ip.startswith("192.168.") and not ip.startswith(("192.168.240.", "192.168.56.")):
            return 100
        if ip.startswith("10.") and ip != "10.0.0.1":
            return 80
        if ip.startswith("172."):
            second = int(ip.split(".")[1])
            if 16 <= second <= 31:
                return 30  # often WSL/Docker
        return 10

    if candidates:
        candidates.sort(key=_score, reverse=True)
        return candidates[0]

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith(("198.18.", "198.19.")):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


# ---------------------------------------------------------------------------
# Zero-Config LAN Auto-Discovery Broadcaster (UDP 18771)
# ---------------------------------------------------------------------------
class DiscoveryBroadcaster:
    def __init__(self, backend, engine: EinkDisplayEngine, http_port: int, host_label: str):
        self.backend = backend
        self.engine = engine
        self.http_port = http_port
        self.host_label = host_label
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False

    def _loop(self):
        os_tag = "Windows" if platform.system().lower() == "windows" else ("macOS" if platform.system().lower() == "darwin" else "Linux")
        while self.running:
            sock = None
            try:
                ip = get_lan_ip()
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                if ip != "127.0.0.1":
                    try:
                        sock.bind((ip, 0))
                    except Exception:
                        pass
                disp = self.backend.get_active_display()
                payload = json.dumps({
                    "service": "eink-monitor",
                    "name": self.host_label,
                    "os": os_tag,
                    "ip": ip,
                    "port": self.http_port,
                    "width": self.engine.width,
                    "height": self.engine.height,
                    "display": disp.name,
                }, ensure_ascii=False).encode("utf-8")
                sock.sendto(payload, ("255.255.255.255", DISCOVERY_UDP_PORT))
                parts = ip.split(".")
                if len(parts) == 4:
                    bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
                    sock.sendto(payload, (bcast, DISCOVERY_UDP_PORT))
            except Exception:
                pass
            finally:
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass
            time.sleep(1.5)


# ---------------------------------------------------------------------------
# Web Control & Preview Dashboard (accessible from PC/Mac browser)
# ---------------------------------------------------------------------------
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>无线墨水副屏 · 控制台</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 820px; margin: 24px auto; padding: 0 16px; color: #111; }
  h1 { border-bottom: 2px solid #111; padding-bottom: 8px; }
  .card { border: 1.5px solid #222; padding: 14px 16px; margin: 14px 0; border-radius: 6px; }
  .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 8px 0; }
  button, select { padding: 7px 14px; font-size: 14px; border: 1.5px solid #111; border-radius: 4px; background: #fff; cursor: pointer; }
  button.pri { background: #111; color: #fff; }
  label { font-size: 14px; display: inline-flex; align-items: center; gap: 6px; }
  #status { font-family: monospace; font-size: 13px; background: #f4f4f4; padding: 8px 10px; border-radius: 4px; }
</style>
</head>
<body>
  <h1>跨平台无线墨水副屏 · 控制台</h1>
  <div id="status">加载中...</div>

  <div class="card">
    <h3>显示器与方向</h3>
    <div class="row">
      <select id="dispSel"></select>
      <button class="pri" onclick="applyDisp()">切换抓取此屏</button>
      <button onclick="rotateVirt(824,1200)">虚拟屏竖屏 824×1200</button>
      <button onclick="rotateVirt(1200,824)">虚拟屏横屏 1200×824</button>
    </div>
  </div>

  <div class="card">
    <h3>90% 整页翻页设置（墨水屏防滚动残影核心）</h3>
    <div class="row">
      <button class="pri" onclick="pageTurn('prev')">▲ 上翻 90%</button>
      <button class="pri" onclick="pageTurn('next')">▼ 下翻 90%</button>
      <label>翻页比例:
        <select id="ratioSel" onchange="saveCfg()">
          <option value="0.80">80%（留 20% 重叠）</option>
          <option value="0.85">85%（留 15% 重叠）</option>
          <option value="0.90" selected>90%（留 10% 重叠 · 推荐）</option>
          <option value="0.95">95%（留 5% 重叠）</option>
        </select>
      </label>
      <label>翻页方式:
        <select id="methodSel" onchange="saveCfg()">
          <option value="wheel">精确 90% 滚轮（不抢主屏焦点）</option>
          <option value="key">原生 PageDown / PageUp</option>
        </select>
      </label>
    </div>
    <div class="row">
      <label><input type="checkbox" id="chkWheel" onchange="saveCfg()"> 鼠标在副屏内滚轮自动转 90% 整页翻页</label>
      <label><input type="checkbox" id="chkGuide" onchange="saveCfg()"> 翻页后标出 10% 重叠接续线</label>
      <label><input type="checkbox" id="chkRestore" onchange="saveCfg()"> 平板点击后自动还原电脑光标回主屏</label>
    </div>
    <div class="row">
      <label>鼠标轨迹防残影策略:
        <select id="cursorSel" onchange="saveCfg()">
          <option value="settle">移动隐身 · 停稳瞬显（无拖尾 · 推荐）</option>
          <option value="off">完全隐藏光标（配合平板触控最纯净）</option>
          <option value="live">实时显示光标</option>
        </select>
      </label>
    </div>
  </div>
<script>
async function refresh() {
  const [h, d] = await Promise.all([fetch('/health').then(r=>r.json()), fetch('/displays').then(r=>r.json())]);
  document.getElementById('status').textContent =
    `主机: ${h.host} (${h.os}) | 地址: http://${h.ip}:${h.port} | 当前屏: ${h.width}x${h.height} | ` +
    `自动校准格数: ${d.config.calibrated_notches} | 最近实测翻页比例: ${d.config.last_measured_frac ? Math.round(d.config.last_measured_frac*100)+'%' : '待测'}`;
  const sel = document.getElementById('dispSel');
  sel.innerHTML = d.displays.map(x =>
    `<option value="${x.id}" ${x.id===d.active.id?'selected':''}>${x.name} [${x.x},${x.y}]</option>`
  ).join('');
  document.getElementById('ratioSel').value = Number(d.config.page_ratio).toFixed(2);
  document.getElementById('methodSel').value = d.config.page_method;
  document.getElementById('chkWheel').checked = d.config.wheel_to_page;
  document.getElementById('chkGuide').checked = d.config.overlap_guide;
  document.getElementById('chkRestore').checked = d.config.restore_cursor;
  document.getElementById('cursorSel').value = d.config.cursor_mode || 'settle';
}
async function applyDisp() {
  await fetch('/select_display', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({id: document.getElementById('dispSel').value})});
  refresh();
}
async function rotateVirt(w, h) {
  await fetch('/select_display', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({virtual_width: w, virtual_height: h})});
  setTimeout(refresh, 500);
}
async function pageTurn(dir) {
  await fetch('/page', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({dir})});
  setTimeout(refresh, 500);
}
async function saveCfg() {
  await fetch('/config', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({
    page_ratio: parseFloat(document.getElementById('ratioSel').value),
    page_method: document.getElementById('methodSel').value,
    wheel_to_page: document.getElementById('chkWheel').checked,
    overlap_guide: document.getElementById('chkGuide').checked,
    restore_cursor: document.getElementById('chkRestore').checked,
    cursor_mode: document.getElementById('cursorSel').value
  })});
  refresh();
}
refresh();
</script>
</body>
</html>
"""


def make_handler(backend, engine: EinkDisplayEngine, http_port: int, host_label: str):
    os_tag = "Windows" if platform.system().lower() == "windows" else ("macOS" if platform.system().lower() == "darwin" else "Linux")

    class MonitorHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            pass

        def _send(self, code: int, ctype: str, data: bytes, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Connection", "keep-alive")
            if extra:
                for k, v in extra.items():
                    self.send_header(k, str(v))
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/health":
                disp = backend.get_active_display()
                body = json.dumps({
                    "ok": True,
                    "service": "eink-monitor",
                    "host": host_label,
                    "os": os_tag,
                    "ip": get_lan_ip(),
                    "port": http_port,
                    "width": engine.width,
                    "height": engine.height,
                    "display": disp.name,
                    "seq": engine.seq,
                    "config": engine.get_config(),
                }, ensure_ascii=False).encode("utf-8")
                self._send(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return

            if path == "/displays":
                displays = [d.to_dict() for d in backend.list_displays()]
                active = backend.get_active_display().to_dict()
                body = json.dumps({
                    "ok": True,
                    "displays": displays,
                    "active": active,
                    "config": engine.get_config(),
                }, ensure_ascii=False).encode("utf-8")
                self._send(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return

            if path == "/":
                self._send(HTTPStatus.OK, "text/html; charset=utf-8", DASHBOARD_HTML.encode("utf-8"))
                return

            if path == "/apk":
                apk_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "EinkMonitor.apk")
                if os.path.isfile(apk_path):
                    with open(apk_path, "rb") as f:
                        data = f.read()
                    self._send(
                        HTTPStatus.OK,
                        "application/vnd.android.package-archive",
                        data,
                        extra={"Content-Disposition": 'attachment; filename="EinkMonitor.apk"'},
                    )
                else:
                    self._send(HTTPStatus.NOT_FOUND, "text/plain", b"EinkMonitor.apk not found")
                return

            if path == "/frame":
                try:
                    since = int(qs.get("since", ["0"])[0])
                except ValueError:
                    since = 0
                mode = qs.get("mode", ["paging"])[0]
                try:
                    contrast = int(qs.get("contrast", ["1"])[0])
                except ValueError:
                    contrast = 1
                force_full = qs.get("full", ["0"])[0] == "1"

                result = engine.wait_for_frame(since, mode=mode, contrast=contrast, force_full=force_full)
                if result is None:
                    self._send(HTTPStatus.NO_CONTENT, "text/plain", b"")
                    return
                seq, (rx, ry, rw, rh), png, (sw, sh), wave, frac = result
                headers = {
                    "X-Seq": seq,
                    "X-Rect": f"{rx},{ry},{rw},{rh}",
                    "X-Screen": f"{sw},{sh}",
                    "X-Wave": wave,
                }
                if frac is not None:
                    headers["X-Page-Frac"] = f"{frac:.2f}"
                self._send(HTTPStatus.OK, "image/png", png, extra=headers)
                return

            self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not Found")

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/input_stream":
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except Exception:
                    pass
                self.close_connection = True
                try:
                    while True:
                        line = self.rfile.readline()
                        if not line:
                            break
                        text = line.decode("utf-8", errors="ignore").strip()
                        if not text:
                            continue
                        try:
                            payload = json.loads(text)
                            if isinstance(payload, dict):
                                action = payload.get("action")
                                if action == "page" or ("dir" in payload and not action):
                                    direction = str(payload.get("dir") or "next")
                                    threading.Thread(
                                        target=engine.trigger_page_turn,
                                        args=(direction,),
                                        daemon=True,
                                    ).start()
                                else:
                                    engine.handle_touch(payload)
                        except Exception:
                            pass
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError, OSError, ValueError):
                    pass
                return

            try:
                payload = self._read_json()
            except Exception as e:
                self._send(HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"ok": False, "error": str(e)}).encode())
                return

            if path == "/page":
                direction = str(payload.get("dir", "next"))
                threading.Thread(target=engine.trigger_page_turn, args=(direction,), daemon=True).start()
                self._send(HTTPStatus.OK, "application/json", b'{"ok":true}')
                return

            if path == "/touch":
                engine.handle_touch(payload)
                self._send(HTTPStatus.OK, "application/json", b'{"ok":true}')
                return

            if path == "/config":
                engine.update_config(payload)
                self._send(HTTPStatus.OK, "application/json", json.dumps({"ok": True, "config": engine.get_config()}).encode())
                return

            if path == "/select_display":
                vw = payload.get("virtual_width")
                vh = payload.get("virtual_height")
                if vw and vh:
                    backend.set_virtual_resolution(int(vw), int(vh))
                if payload.get("id"):
                    backend.select_display(str(payload["id"]))
                active = backend.get_active_display()
                # Force next frame refresh
                with engine.cond:
                    engine.prev_q = None
                self._send(HTTPStatus.OK, "application/json", json.dumps({"ok": True, "active": active.to_dict()}).encode())
                return

            self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not Found")

    return MonitorHandler


def main():
    parser = argparse.ArgumentParser(description="Cross-Platform Wireless E-ink Secondary Monitor Server")
    parser.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP listen port (default: 18770)")
    parser.add_argument("--virtual-display", action="store_true", help="Auto-create a dedicated virtual display (Parsec VDD on Win / CGVirtualDisplay on Mac)")
    parser.add_argument("--width", type=int, default=824, help="Virtual display width (824 portrait / 1200 landscape)")
    parser.add_argument("--height", type=int, default=1200, help="Virtual display height (1200 portrait / 824 landscape)")
    parser.add_argument("--display", type=str, default=None, help="Explicit display ID to capture (1, 2, ...)")
    parser.add_argument("--page-ratio", type=float, default=0.90, help="Target whole-page turn ratio (default: 0.90)")
    parser.add_argument("--no-wheel-hook", action="store_true", help="Disable automatic mouse-wheel-to-90%%-page interception on Display #2")
    parser.add_argument("--name", type=str, default=socket.gethostname(), help="Friendly host name shown on H9 auto-discovery list")
    args = parser.parse_args()

    backend = create_backend()
    print(f"[server] starting backend={backend.platform_name} virtual={args.virtual_display} ({args.width}x{args.height})", flush=True)
    backend.start(virtual_display=args.virtual_display, width=args.width, height=args.height)
    if args.display:
        backend.select_display(args.display)

    active = backend.get_active_display()
    print(f"[server] active display: id={active.id} name='{active.name}' rect=({active.x},{active.y},{active.width}x{active.height})", flush=True)

    engine = EinkDisplayEngine(backend)
    engine.page_ratio = args.page_ratio
    if not args.no_wheel_hook:
        hook_ok = backend.start_wheel_hook(
            on_page_turn=engine.trigger_page_turn,
            is_enabled=lambda: engine.wheel_to_page,
        )
        print(f"[server] Display #2 wheel-to-90%-page hook: {'ACTIVE' if hook_ok else 'OFF'}", flush=True)

    broadcaster = DiscoveryBroadcaster(backend, engine, args.port, args.name)
    httpd = ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(backend, engine, args.port, args.name))
    httpd.daemon_threads = True

    def _shutdown(signum=None, frame=None):
        print("\n[server] shutting down cleanly...", flush=True)
        broadcaster.stop()
        engine.stop()
        backend.stop()
        os._exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    ip = get_lan_ip()
    print(f"[server] READY -> http://{ip}:{args.port} (UDP discovery :{DISCOVERY_UDP_PORT})", flush=True)
    try:
        httpd.serve_forever()
    finally:
        _shutdown()


if __name__ == "__main__":
    main()
