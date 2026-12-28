"""安全加固版 CDP Relay 服务（修复写锁、WS 分片帧重组、断连唤醒与 /cmd 鉴权）。

修复清单（盲审 P0）：
  1. ws_send 加写锁，消除多线程 POST /cmd 与 ws_loop pong 交错破坏帧流；
  2. 完整支持 RFC 6455 分片帧重组（FIN 位 + 0x0 续帧），大截图 (>64KB) 不再超时丢包；
  3. 扩展断开时立即唤醒所有 pending 队列返回错误，不再白等 90s；
  4. 强制随机默认 Token（secrets.token_hex(24)）+ hmac.compare_digest 常量时间比对 +
     POST /cmd 必须携带 `X-Relay-Token` 或 `Authorization: Bearer <token>` 鉴权。
"""

import base64
import hashlib
import hmac
import json
import os
import queue
import secrets
import struct
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pathlib import Path
from ..config import WORKSPACE_DIR

DEFAULT_PORT = int(os.environ.get("JOBPILOT_RELAY_PORT") or 18793)
RELAY_TOKEN_FILE = WORKSPACE_DIR / ".relay_token"


def load_or_create_gateway_token(explicit: str = "") -> str:
    if explicit:
        return explicit
    env_tok = os.environ.get("JOBPILOT_RELAY_TOKEN") or os.environ.get("OPENCLAW_GATEWAY_TOKEN")
    if env_tok:
        return env_tok.strip()
    if RELAY_TOKEN_FILE.is_file():
        saved = RELAY_TOKEN_FILE.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    tok = secrets.token_hex(24)
    RELAY_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    RELAY_TOKEN_FILE.write_text(tok + "\n", encoding="utf-8")
    try:
        os.chmod(RELAY_TOKEN_FILE, 0o600)
    except OSError:
        pass
    return tok


def relay_token(token: str, port: int) -> str:
    msg = f"openclaw-extension-relay-v1:{port}".encode()
    return hmac.new(token.encode(), msg, hashlib.sha256).hexdigest()


def ws_frame(payload: bytes, opcode: int = 0x1, fin: bool = True) -> bytes:
    header = bytearray([(0x80 if fin else 0x00) | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += struct.pack(">H", n)
    else:
        header.append(127)
        header += struct.pack(">Q", n)
    return bytes(header) + payload


def ws_read_frame(recv_fn, buf: bytearray):
    """读取单个 RFC 6455 帧，返回 (fin, opcode, payload_bytes)。"""
    def need(n: int):
        while len(buf) < n:
            chunk = recv_fn(65536)
            if not chunk:
                raise ConnectionError("eof")
            buf.extend(chunk)

    need(2)
    b1, b2 = buf[0], buf[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    off = 2
    if length == 126:
        need(4)
        length = struct.unpack_from(">H", buf, 2)[0]
        off = 4
    elif length == 127:
        need(10)
        length = struct.unpack_from(">Q", buf, 2)[0]
        off = 10
    mask = None
    if masked:
        need(off + 4)
        mask = bytes(buf[off:off + 4])
        off += 4
    need(off + length)
    payload = bytes(buf[off:off + length])
    del buf[:off + length]
    if mask:
        payload = bytes(payload[i] ^ mask[i % 4] for i in range(len(payload)))
    return fin, opcode, payload


def ws_read_message(recv_fn, buf: bytearray, on_ping=None):
    """读取完整 WebSocket 消息（自动重组跨帧分片，处理控制帧 ping/close）。"""
    frag_opcode = None
    fragments = []
    while True:
        fin, opcode, payload = ws_read_frame(recv_fn, buf)
        if opcode == 0x8:  # close
            return 0x8, payload
        if opcode == 0x9:  # ping (control frames can interleave fragments)
            if on_ping:
                on_ping(payload)
            continue
        if opcode == 0xA:  # pong
            continue
        if opcode == 0x0:  # continuation frame
            if frag_opcode is None:
                continue
            fragments.append(payload)
            if fin:
                return frag_opcode, b"".join(fragments)
        else:  # text(0x1) or binary(0x2)
            if fin:
                return opcode, payload
            frag_opcode = opcode
            fragments = [payload]


class RelayState:
    def __init__(self, port: int = DEFAULT_PORT, gateway_token: str = ""):
        self.port = int(port)
        self.gateway_token = load_or_create_gateway_token(gateway_token)
        self.expected_token = relay_token(self.gateway_token, self.port)
        self.sock = None
        self.tabs = {}
        self.pending = {}
        self.next_id = 1
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()

    def ws_send_bytes(self, sock, data: bytes) -> None:
        with self.write_lock:
            sock.sendall(data)

    def ws_send_json(self, sock, obj) -> None:
        self.ws_send_bytes(sock, ws_frame(json.dumps(obj, ensure_ascii=False).encode("utf-8"), opcode=0x1))

    def fail_all_pending(self, reason: str) -> None:
        with self.lock:
            pending_items = list(self.pending.values())
            self.pending.clear()
        for q in pending_items:
            q.put({"error": reason})


def ws_loop(state: RelayState, sock) -> None:
    buf = bytearray()
    try:
        while True:
            opcode, payload = ws_read_message(
                sock.recv, buf,
                on_ping=lambda p: state.ws_send_bytes(sock, ws_frame(p, opcode=0xA)),
            )
            if opcode == 0x8:
                break
            if opcode not in (0x1, 0x2):
                continue
            try:
                msg = json.loads(payload.decode("utf-8", "ignore"))
            except Exception:
                continue

            if msg.get("type") == "req" and msg.get("method") == "connect":
                state.ws_send_json(sock, {"type": "res", "id": msg.get("id"), "ok": True, "payload": {}})
                print("[relay] handshake ok", flush=True)
                continue

            mid = msg.get("id")
            if isinstance(mid, int):
                with state.lock:
                    q = state.pending.pop(mid, None)
                if q:
                    q.put(msg)
                continue

            if msg.get("method") == "forwardCDPEvent":
                p = msg.get("params") or {}
                inner = p.get("params") or {}
                if p.get("method") == "Target.attachedToTarget":
                    sid = inner.get("sessionId")
                    ti = inner.get("targetInfo") or {}
                    if sid:
                        with state.lock:
                            state.tabs[sid] = {
                                "targetId": ti.get("targetId"),
                                "url": ti.get("url"),
                                "title": ti.get("title"),
                            }
                elif p.get("method") == "Target.detachedFromTarget":
                    sid = inner.get("sessionId")
                    with state.lock:
                        state.tabs.pop(sid, None)
    except Exception as e:
        print("[relay] ws loop ended:", e, flush=True)
    finally:
        with state.lock:
            if state.sock is sock:
                state.sock = None
        state.fail_all_pending("extension_disconnected")
        try:
            sock.close()
        except Exception:
            pass


def make_handler(state: RelayState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "JobPilotRelay/2.0"

        def log_message(self, fmt, *args):
            print("[relay] http " + (fmt % args), flush=True)

        def _send_json(self, code: int, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized_cmd(self) -> bool:
            got = self.headers.get("X-Relay-Token") or ""
            if not got:
                auth = self.headers.get("Authorization") or ""
                if auth.lower().startswith("bearer "):
                    got = auth[7:].strip()
            return (
                hmac.compare_digest(got, state.expected_token)
                or hmac.compare_digest(got, state.gateway_token)
            )

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if self.headers.get("Upgrade", "").lower() == "websocket" and parsed.path == "/extension":
                qs = urllib.parse.parse_qs(parsed.query)
                got = (qs.get("token") or [""])[0]
                if not hmac.compare_digest(got, state.expected_token):
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                key = self.headers.get("Sec-WebSocket-Key", "")
                accept = base64.b64encode(
                    hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
                ).decode()
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept)
                self.end_headers()

                sock = self.connection
                with state.lock:
                    state.sock = sock
                    state.tabs.clear()
                state.ws_send_json(sock, {
                    "type": "event",
                    "event": "connect.challenge",
                    "payload": {"nonce": secrets.token_hex(16)},
                })
                ws_loop(state, sock)
                self.close_connection = True
                return

            if parsed.path == "/health":
                with state.lock:
                    self._send_json(200, {"extension": state.sock is not None, "tabs": dict(state.tabs)})
                return

            if parsed.path == "/json/version":
                self._send_json(200, {"Browser": "jobpilot-relay", "Protocol-Version": "1.3"})
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/cmd":
                self._send_json(404, {"error": "not found"})
                return
            if not self._authorized_cmd():
                self._send_json(401, {"error": "unauthorized: missing or invalid X-Relay-Token"})
                return

            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception as e:
                self._send_json(400, {"error": f"bad json: {e}"})
                return

            with state.lock:
                sock = state.sock
                if sock is None:
                    self._send_json(503, {"error": "extension not connected"})
                    return
                mid = state.next_id
                state.next_id += 1
                q = queue.Queue()
                state.pending[mid] = q

            try:
                state.ws_send_json(sock, {"id": mid, "method": "forwardCDPCommand", "params": body})
            except Exception as e:
                with state.lock:
                    state.pending.pop(mid, None)
                self._send_json(502, {"error": f"send failed: {e}"})
                return

            try:
                resp = q.get(timeout=90)
            except queue.Empty:
                with state.lock:
                    state.pending.pop(mid, None)
                self._send_json(504, {"error": "timeout"})
                return

            self._send_json(200, resp)

    return Handler


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def run_relay(port: int = DEFAULT_PORT, gateway_token: str = "") -> None:
    state = RelayState(port=port, gateway_token=gateway_token)
    srv = RelayServer(("127.0.0.1", port), make_handler(state))
    print(f"[relay] listening on 127.0.0.1:{port}", flush=True)
    print(f"[relay] extension token: {state.expected_token}", flush=True)
    print("[relay] 本地 /cmd 请求请通过 JOBPILOT_RELAY_TOKEN 环境变量自动鉴权。", flush=True)
    srv.serve_forever()
