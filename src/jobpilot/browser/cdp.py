"""跨平台 Chrome 自动探测 + 统一 CDP / Relay 客户端。"""

import base64
import itertools
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from typing import Optional

from .relay import DEFAULT_PORT, RELAY_TOKEN_FILE, relay_token, ws_read_message


def find_chrome_binary() -> Optional[str]:
    """跨平台自动定位 Chrome / Chromium / Edge 可执行文件（零 Windows 硬编码）。"""
    env_bin = os.environ.get("JOBPILOT_CHROME_BIN") or os.environ.get("CHROME_BIN")
    if env_bin and os.path.isfile(env_bin):
        return env_bin

    names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"]
    for name in names:
        found = shutil.which(name)
        if found:
            return found

    candidates = []
    if sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    elif os.name == "nt":
        for root in (os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", ""), os.environ.get("LOCALAPPDATA", "")):
            if root:
                candidates.append(os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"))
                candidates.append(os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"))
    else:
        # WSL 环境下也支持回落探测 Windows 宿主机 Chrome
        candidates += [
            "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe",
            "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe",
        ]

    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RelayCDP:
    """连接本地加固版 Relay 的 CDP 客户端（自动携带鉴权头，支持动态会话自动发现）。"""

    def __init__(self, port: int = None, session: str = "", token: str = "", timeout: int = 90):
        self.port = int(port or os.environ.get("JOBPILOT_RELAY_PORT") or DEFAULT_PORT)
        self.session = session or os.environ.get("JOBPILOT_RELAY_SESSION") or ""
        raw_tok = token or os.environ.get("JOBPILOT_RELAY_TOKEN") or os.environ.get("OPENCLAW_GATEWAY_TOKEN") or ""
        if not raw_tok and RELAY_TOKEN_FILE.is_file():
            raw_tok = RELAY_TOKEN_FILE.read_text(encoding="utf-8").strip()
        # 兼容传入原始网关 Token 或已派生的 64 位 hex expected_token（服务端二者均放行）
        self.token = raw_tok
        self.timeout = timeout

    def health(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=10) as r:
            return json.load(r)

    def resolve_session(self, url_hint: str = "") -> str:
        if self.session:
            return self.session
        h = self.health()
        tabs = h.get("tabs") or {}
        if url_hint:
            for sid, info in tabs.items():
                if url_hint in (info.get("url") or ""):
                    self.session = sid
                    return sid
        if tabs:
            self.session = next(iter(tabs.keys()))
            return self.session
        raise RuntimeError("Relay 未检测到已附加标签页，请先在浏览器中点击扩展附加目标页面。")

    def send(self, method: str, params=None):
        sid = self.resolve_session()
        body = json.dumps({"method": method, "params": params or {}, "sessionId": sid}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-Relay-Token"] = self.token
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/cmd", data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            resp = json.load(r)
        if "error" in resp:
            raise RuntimeError(f"{method}: {resp['error']}")
        return resp.get("result", {})

    def val(self, expr: str):
        r = self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if r.get("exceptionDetails"):
            return None
        return r.get("result", {}).get("value")

    def ensure_focus(self, force: bool = False) -> bool:
        try:
            if force or self.val("document.hasFocus()") is not True:
                self.send("Page.bringToFront", {})
                time.sleep(0.5)
                return self.val("document.hasFocus()") is True
            return True
        except Exception:
            return False


def _ws_client_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """RFC 6455 客户端掩码帧（纯标准库，零第三方 websocket 依赖）。"""
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", n)
    mask = secrets.token_bytes(4)
    masked = bytes(payload[i] ^ mask[i % 4] for i in range(n))
    return bytes(header) + mask + masked


class DirectCDP:
    """纯标准库直连 Chrome DevTools WebSocket 客户端（配合 launch_isolated_chrome 使用）。"""

    def __init__(self, ws_url: str, timeout: float = 60.0):
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self.sock.sendall(req)
        self._buf = bytearray()
        while b"\r\n\r\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket 握手中断")
            self._buf.extend(chunk)
        sep = self._buf.index(b"\r\n\r\n")
        head = bytes(self._buf[:sep]).decode("ascii", errors="replace")
        del self._buf[:sep + 4]
        if " 101 " not in head.splitlines()[0]:
            raise ConnectionError(f"WebSocket 握手被拒绝: {head.splitlines()[0]}")
        self._ids = itertools.count(1)

    def send(self, method: str, params=None, timeout: float = 60.0):
        cid = next(self._ids)
        msg = json.dumps({"id": cid, "method": method, "params": params or {}}).encode("utf-8")
        self.sock.settimeout(timeout)
        self.sock.sendall(_ws_client_frame(msg, opcode=0x1))
        while True:
            opcode, payload = ws_read_message(
                self.sock.recv, self._buf,
                on_ping=lambda p: self.sock.sendall(_ws_client_frame(p, opcode=0xA)),
            )
            if opcode == 0x8:
                raise ConnectionError("CDP WebSocket 已关闭")
            if opcode not in (0x1, 0x2):
                continue
            r = json.loads(payload.decode("utf-8", errors="replace"))
            if r.get("id") == cid:
                if "error" in r:
                    raise RuntimeError(f"{method}: {r['error']}")
                return r.get("result", {})

    def val(self, expr: str, timeout: float = 60.0):
        r = self.send(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
            timeout=timeout,
        )
        if r.get("exceptionDetails"):
            return None
        return r.get("result", {}).get("value")

    def goto(self, url: str, wait: float = 2.0) -> str:
        self.send("Page.navigate", {"url": url})
        time.sleep(wait)
        for _ in range(20):
            if self.val("document.readyState") == "complete":
                break
            time.sleep(0.3)
        return self.val("location.href") or ""

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def launch_isolated_chrome(headless: bool = True, port: int = None):
    """启动隔离 profile 的本地 Chrome（随机空闲端口，不限制本机回环源外访问）。"""
    chrome = find_chrome_binary()
    if not chrome:
        raise RuntimeError("未找到 Chrome/Chromium/Edge，请安装浏览器或设置 JOBPILOT_CHROME_BIN 环境变量。")
    p = port or pick_free_port()
    profile_dir = tempfile.mkdtemp(prefix="jobpilot-chrome-")
    args = [
        chrome,
        f"--remote-debugging-port={p}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1400,1000",
    ]
    if headless:
        args.append("--headless=new")
    args.append("about:blank")
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{p}/json", timeout=2) as r:
                for t in json.load(r):
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        return proc, t["webSocketDebuggerUrl"], profile_dir
        except Exception:
            pass
        time.sleep(0.4)
    proc.terminate()
    raise RuntimeError("Chrome 调试端口启动超时")
