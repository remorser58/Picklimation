"""Offline Aside Browser MCP and loopback Chrome CDP bridge tests for Picklimation."""
import base64
import hashlib
import http.server
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import host_os
import browser_bridge as bb
from browser_bridge import BrowserBridge, BrowserError, BrowserTarget, provider_url
from browser_queue import BrowserRunner, binding
from ledger import Ledger


UUID1 = "00000000-0000-4000-8000-000000000001"


class FakeAsideMixin:
    def _make_fake_aside(self, script_dir: Path, state_file: Path, log_file: Path) -> str:
        script = script_dir / "aside.py"
        script.write_text(
            f"""
import json, sys
from pathlib import Path

STATE = Path({str(state_file)!r})
LOG = Path({str(log_file)!r})

if sys.argv[1:4] == ["host", "profiles", "--json"]:
    print(json.dumps({{"profiles": [{{"profileId": {UUID1!r}, "label": "Work", "connected": True}}]}}))
    sys.exit(0)

if sys.argv[1:4] == ["mcp", "--profile", {UUID1!r}]:
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        rid = msg["id"]
        method = msg.get("method")
        if method == "initialize":
            out = {{"protocolVersion": "2025-06-18", "capabilities": {{}}}}
        elif method == "tools/call":
            code = msg["params"]["arguments"]["code"]
            if "openTab(" in code:
                mark = code.split("console.log(")[1].split(" +")[0]
                mark_str = json.loads(mark)
                out = {{"content": [{{"type": "text", "text": mark_str + "tab-1"}}]}}
            elif "closeTab(" in code:
                out = {{"content": [{{"type": "text", "text": "closed"}}]}}
            elif "twoapiTab.goto" in code or "bringToFront" in code or "handOff" in code:
                mark = code.split("console.log(")[1].split(" +")[0]
                mark_str = json.loads(mark)
                out = {{"content": [{{"type": "text", "text": mark_str + json.dumps({{"ok": True}})}}]}}
            elif "twoapiTab.evaluate" in code:
                mark = code.split("console.log(")[1].split(" +")[0]
                mark_str = json.loads(mark)
                state = json.loads(STATE.read_text(encoding="utf-8"))
                if "promptText =>" in code:
                    state["sends"] = state.get("sends", 0) + 1
                    if state.get("reply_on_send"):
                        sent = json.JSONDecoder().raw_decode(code.rsplit('}}, {{"text":', 1)[-1].lstrip())[0]
                        state["texts"] = [*state.get("texts", []), sent, state["reply_on_send"]]
                        state["turns"] = [["user", sent], ["assistant", state["reply_on_send"]]]
                        state["finished"] = True
                    STATE.write_text(json.dumps(state), encoding="utf-8")
                    LOG.write_text(LOG.read_text() + "SEND\\n" if LOG.exists() else "SEND\\n")
                    payload = {{"ok": True, "value": {{"ok": True, "method": "button"}}}}
                elif "location.reload" in code or "window.scrollBy" in code or "window.focus" in code:
                    payload = {{"ok": True, "value": True}}
                else:
                    payload = {{"ok": True, "value": state}}
                out = {{"content": [{{"type": "text", "text": mark_str + json.dumps(payload)}}]}}
            else:
                out = {{"content": [{{"type": "text", "text": "unknown"}}]}}
        else:
            out = {{}}
        print(json.dumps({{"jsonrpc": "2.0", "id": rid, "result": out}}), flush=True)
""",
            encoding="utf-8",
        )
        name, launch = host_os.launcher("aside", sys.executable, str(script))
        aside_bin = script_dir / name
        aside_bin.write_bytes(launch)
        os.chmod(aside_bin, 0o755)
        return str(aside_bin)


def _ws_read_client_frame(sock):
    hdr = sock.recv(2)
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", sock.recv(2))[0]
    mask = sock.recv(4)
    raw = bytearray()
    while len(raw) < length:
        raw.extend(sock.recv(length - len(raw)))
    return bytes(b ^ mask[i & 3] for i, b in enumerate(raw))


def _ws_send_server_text(sock, text):
    data = text.encode("utf-8")
    head = bytearray([0x81])
    if len(data) < 126:
        head.append(len(data))
    else:
        head.append(126)
        head.extend(struct.pack("!H", len(data)))
    sock.sendall(bytes(head) + data)


class BrowserBridgeTests(FakeAsideMixin, unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve() / "home"
        self.bin_dir = Path(td.name).resolve() / "bin"
        self.bin_dir.mkdir()
        self.state_file = Path(td.name).resolve() / "page.json"
        self.log_file = Path(td.name).resolve() / "send.log"

    def test_provider_url_validation(self):
        self.assertEqual(provider_url(None), "https://www.pickle.com/")
        self.assertEqual(provider_url("https://pickle.com/chat/1"), "https://pickle.com/chat/1")
        for bad in (
            "http://www.pickle.com/",
            "https://evil.example/",
            "https://user@www.pickle.com/",
            "https://www.pickle.com/#frag",
        ):
            with self.assertRaises(BrowserError):
                provider_url(bad)

    def test_aside_ask_approval_gate_and_single_send_receipt(self):
        self.state_file.write_text(json.dumps({
            "app_open": True, "has_composer": True, "busy": False,
            "url": "https://www.pickle.com/", "title": "Pickle",
            "texts": ["안녕하세요"], "buttons": ["Send"],
            "turns": [],
            "reply_on_send": "피클 답변 완료",
        }), encoding="utf-8")
        aside_bin = self._make_fake_aside(self.bin_dir, self.state_file, self.log_file)
        with mock.patch.object(bb, "aside_command", return_value=aside_bin):
            bridge = BrowserBridge(BrowserTarget(transport="aside", aside_profile=UUID1), self.home)
            self.addCleanup(bridge.close)
            self.assertTrue(bridge.binding_id().startswith("aside:"))
            self.assertTrue(bridge.status()["ready"])
            outcome, output = bridge.ask("job-1", "질문", wait=5)
            self.assertEqual((outcome, output), ("completed", "피클 답변 완료"))
            # Repeating the same job_id replays the cached receipt without touching Aside again.
            self.assertEqual(bridge.ask("job-1", "질문", wait=5), ("completed", "피클 답변 완료"))
            self.assertEqual(len(self.log_file.read_text().splitlines()), 1)

            # Payment/booking gate blocks cleanly.
            self.state_file.write_text(json.dumps({
                "app_open": True, "has_composer": True, "busy": False,
                "texts": ["결제 확인을 눌러주세요"], "buttons": ["결제하기"],
            }), encoding="utf-8")
            obs = bridge.observe()
            self.assertFalse(obs["ready"])
            self.assertEqual(obs["code"], "action_approval_required")
            self.assertEqual(bridge.ask("job-2", "결제", wait=5), ("failed", None))
            self.assertTrue(bridge.show("confirm needed"))
            self.assertEqual(bridge.control("refresh")["code"], "action_approval_required")
            with self.assertRaises(BrowserError):
                bridge.control("click_pay")

    def test_cdp_loopback_websocket_roundtrip_and_runner(self):
        # Free port for HTTP + WS on loopback
        ws_sock_probe = socket.socket()
        ws_sock_probe.bind(("127.0.0.1", 0))
        ws_port = ws_sock_probe.getsockname()[1]
        ws_sock_probe.close()

        state = {"app_open": True, "has_composer": True, "busy": False,
                 "texts": ["준비됨"], "buttons": ["Send"], "turns": []}
        ws_server = socket.socket()
        ws_server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ws_server.bind(("127.0.0.1", ws_port))
        ws_server.listen(2)
        self.addCleanup(ws_server.close)

        def ws_worker():
            conn, _ = ws_server.accept()
            with conn:
                buf = conn.recv(4096).decode("latin1")
                key_line = [ln for ln in buf.splitlines() if ln.lower().startswith("sec-websocket-key:")][0]
                sec_key = key_line.split(":", 1)[1].strip()
                accept = base64.b64encode(
                    hashlib.sha1((sec_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
                ).decode()
                conn.sendall((
                    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                    f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("latin1"))
                while True:
                    try:
                        req = json.loads(_ws_read_client_frame(conn).decode("utf-8"))
                    except Exception:
                        break
                    expr = req["params"]["expression"]
                    if "promptText =>" in expr:
                        sent = json.JSONDecoder().raw_decode(expr.rsplit(')({"text":', 1)[-1].lstrip())[0]
                        state["texts"] = [*state["texts"], sent, "CDP 응답 완료"]
                        state["turns"] = [["user", sent], ["assistant", "CDP 응답 완료"]]
                        state["finished"] = True
                        val = {"ok": True, "method": "button"}
                    else:
                        val = state
                    _ws_send_server_text(conn, json.dumps({"id": req["id"], "result": {"result": {"value": val}}}))

        threading.Thread(target=ws_worker, daemon=True).start()

        class CDPHTTP(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/json/list":
                    body = json.dumps([{
                        "id": "page-1", "type": "page", "url": "https://www.pickle.com/",
                        "webSocketDebuggerUrl": f"ws://127.0.0.1:{ws_port}/devtools/page/1",
                    }]).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CDPHTTP)
        threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        bridge = BrowserBridge(BrowserTarget(transport="cdp", cdp_port=httpd.server_port), self.home)
        self.addCleanup(bridge.close)
        self.assertTrue(bridge.binding_id().startswith("cdp:"))
        self.assertEqual(len(binding(bridge, "picklimation")), 64)

        ledger_path = self.home / "jobs.sqlite3"
        db = Ledger(ledger_path, create=True, device_binding=bridge.binding_id())
        runner = BrowserRunner(db, bridge)
        job, _ = db.submit("cdp-k1", {"model": "picklimation", "prompt": "CDP 테스트", "role": "worker"})
        self.assertTrue(runner.once())
        self.assertEqual(db.get(job["id"])["output"], "CDP 응답 완료")
