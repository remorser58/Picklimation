"""Local Aside Browser MCP and Chrome CDP bridge for Pickle (pickle.com).

Pure Python 3.10+ standard library. Never exports cookies/tokens, never executes
arbitrary remote code, and never auto-clicks payment, order, booking,
subscription-cancel, or phone-call approval prompts (action_approval_required).
"""
import base64
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid

import native_input
import web_turn
from device_bridge import classify_texts
from ledger import DEFAULT_ACCOUNT, valid_account


PROVIDER = "picklimation"
APP_NAME = "Pickle Web"
DEFAULT_URL = "https://www.pickle.com/"
ALLOWED_HOSTS = ("www.pickle.com", "pickle.com")
ASIDE_PROFILE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CHROME_PROFILE = re.compile(r"Default|Profile [1-9][0-9]{0,3}")
DEFAULT_CDP_PORT = 9222
MAX_WIRE = 1024 * 1024


class BrowserError(Exception):
    """Operational error with a stable machine code and no secrets in the message."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or path.resolve() != path):
        raise BrowserError("browser_directory_refused")


def aside_command():
    """Return the executable Aside CLI path (`aside` on PATH or ~/.local/bin/aside), or None."""
    for candidate in (shutil.which("aside"), str(Path.home() / ".local" / "bin" / "aside")):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return str(Path(candidate).absolute())
    return None


def validate_cdp_port(port):
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def provider_url(url=None):
    target = DEFAULT_URL if url is None else url
    if not isinstance(target, str) or not target or any(ch.isspace() for ch in target):
        raise BrowserError("browser_url_refused")
    try:
        parsed = urllib.parse.urlsplit(target)
        path = parsed.path or "/"
        valid = (
            parsed.scheme == "https"
            and parsed.hostname in ALLOWED_HOSTS
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
            and not parsed.fragment
            and "\0" not in target
            and bool(re.fullmatch(r"/[A-Za-z0-9._~/-]{0,200}", path))
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise BrowserError("browser_url_refused")
    suffix = ("?" + parsed.query) if parsed.query else ""
    return f"https://{parsed.hostname}{path}{suffix}"


def _read_ws_frame(sock):
    def read_exact(n):
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise BrowserError("browser_disconnected")
            buf.extend(chunk)
        return bytes(buf)

    hdr = read_exact(2)
    fin = (hdr[0] & 0x80) != 0
    opcode = hdr[0] & 0x0F
    masked = (hdr[1] & 0x80) != 0
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact(8))[0]
    if length > MAX_WIRE:
        raise BrowserError("cdp_protocol_error")
    mask_key = read_exact(4) if masked else b""
    payload = read_exact(length)
    if masked:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return fin, opcode, payload


def _send_ws_text(sock, text):
    payload = text.encode("utf-8")
    mask_key = secrets.token_bytes(4)
    header = bytearray([0x81])
    size = len(payload)
    if size < 126:
        header.append(0x80 | size)
    elif size < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", size))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", size))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


class _CDPSession:
    """Minimal loopback RFC 6455 WebSocket client for Chrome DevTools Protocol."""

    def __init__(self, cdp_port, url):
        self.cdp_port = cdp_port
        self.url = url
        self._sock = None
        self._target_id = None
        self._owned_target = False
        self._seq = 0
        self._lock = threading.Lock()

    def _http(self, method, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.cdp_port, timeout=5)
        try:
            conn.request(method, path, headers={"Host": f"127.0.0.1:{self.cdp_port}"})
            res = conn.getresponse()
            raw = res.read(MAX_WIRE + 1)
            if res.status != 200 or len(raw) > MAX_WIRE:
                raise BrowserError("cdp_unavailable")
            return json.loads(raw.decode("utf-8"))
        except BrowserError:
            raise
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            raise BrowserError("cdp_unavailable") from None
        finally:
            conn.close()

    def ensure_connected(self):
        with self._lock:
            if self._sock is not None:
                return
            pages = self._http("GET", "/json/list")
            if not isinstance(pages, list):
                raise BrowserError("cdp_protocol_error")
            candidates = [
                p for p in pages if isinstance(p, dict) and p.get("type") == "page"
                and p.get("url") == self.url and isinstance(p.get("webSocketDebuggerUrl"), str)
            ]
            if len(candidates) > 1:
                raise BrowserError("browser_ambiguous_tab")
            if candidates:
                chosen = candidates[0]
            else:
                encoded = urllib.parse.quote(self.url, safe=":/?&=")
                chosen = self._http("PUT", f"/json/new?{encoded}")
                self._owned_target = True
            if not isinstance(chosen, dict) or not isinstance(chosen.get("webSocketDebuggerUrl"), str):
                raise BrowserError("cdp_protocol_error")
            try:
                parsed = urllib.parse.urlsplit(chosen["webSocketDebuggerUrl"])
                port = parsed.port or self.cdp_port
            except ValueError:
                raise BrowserError("cdp_protocol_error") from None
            if parsed.scheme != "ws" or parsed.hostname not in ("127.0.0.1", "localhost"):
                raise BrowserError("cdp_protocol_error")
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            sock = socket.create_connection(("127.0.0.1", port), timeout=10)
            try:
                key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
                req = (
                    f"GET {path} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n"
                    "Sec-WebSocket-Version: 13\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req)
                buf = bytearray()
                while b"\r\n\r\n" not in buf and len(buf) < 8192:
                    chunk = sock.recv(1024)
                    if not chunk:
                        raise BrowserError("cdp_unavailable")
                    buf.extend(chunk)
                head = buf.split(b"\r\n\r\n", 1)[0].decode("latin1")
                if not head.startswith("HTTP/1.1 101"):
                    raise BrowserError("cdp_protocol_error")
                expected_accept = base64.b64encode(
                    hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
                ).decode("ascii")
                if f"sec-websocket-accept: {expected_accept}".lower() not in head.lower():
                    raise BrowserError("cdp_protocol_error")
                self._sock = sock
            finally:
                if self._sock is not sock:
                    sock.close()
            self._target_id = chosen.get("id")

    def call(self, method, params=None, timeout=15):
        self.ensure_connected()
        with self._lock:
            self._seq += 1
            msg_id = self._seq
            sock = self._sock
            sock.settimeout(timeout)
            try:
                _send_ws_text(sock, json.dumps({"id": msg_id, "method": method, "params": params or {}}))
                deadline = time.monotonic() + timeout
                fragments = []
                while time.monotonic() < deadline:
                    fin, opcode, payload = _read_ws_frame(sock)
                    if opcode == 0x8:
                        raise BrowserError("browser_disconnected")
                    if opcode == 0x9:
                        continue
                    if opcode in (0x1, 0x0):
                        fragments.append(payload)
                        if not fin:
                            continue
                        raw = b"".join(fragments)
                        fragments.clear()
                        frame = json.loads(raw.decode("utf-8"))
                        if isinstance(frame, dict) and frame.get("id") == msg_id:
                            if "error" in frame:
                                raise BrowserError("cdp_protocol_error")
                            return frame.get("result") or {}
                raise BrowserError("browser_timeout")
            except BrowserError:
                self.close()
                raise
            except (OSError, ValueError, UnicodeError, TimeoutError):
                self.close()
                raise BrowserError("cdp_unavailable") from None

    def eval_fn(self, fn_src, arg=None, timeout=15):
        call_expr = f"({fn_src})({json.dumps(arg, ensure_ascii=False)})"
        res = self.call(
            "Runtime.evaluate",
            {"expression": call_expr, "returnByValue": True, "awaitPromise": True},
            timeout=timeout,
        )
        if res.get("exceptionDetails"):
            raise BrowserError("browser_page_changed")
        return (res.get("result") or {}).get("value")

    def close(self):
        sock, tid, owned = self._sock, self._target_id, self._owned_target
        self._sock = None
        self._target_id = None
        self._owned_target = False
        if sock is not None:
            with suppress(OSError):
                sock.close()
        if owned and tid:
            with suppress(Exception):
                self._http("GET", f"/json/close/{urllib.parse.quote(tid, safe='')}")


class _AsideSession:
    """Aside Browser MCP stdio session (`aside mcp --profile <uuid>`)."""

    def __init__(self, command, profile, url, title=APP_NAME):
        self.command = command
        self.profile = profile
        self.url = url
        self.title = title
        self._proc = None
        self._seq = 0
        self._opened = False
        self._lock = threading.Lock()

    def ensure_connected(self):
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._opened:
                return
            self.close()
            try:
                proc = subprocess.Popen(
                    [self.command, "mcp", "--profile", self.profile],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    start_new_session=True,
                )
            except OSError:
                raise BrowserError("aside_unavailable") from None
            self._proc = proc
            self._buffer = bytearray()
            init = self._rpc_locked(
                "initialize",
                {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": PROVIDER, "version": "1"}},
                timeout=15,
            )
            if not isinstance(init, dict):
                self.close()
                raise BrowserError("aside_unavailable")
            self._notify_locked("notifications/initialized")
            mark = f"2api:{uuid.uuid4()}:"
            opened = self._repl_locked(
                f"const twoapiTab = await openTab({json.dumps(self.url)}); "
                f"console.log({json.dumps(mark)} + twoapiTab.targetId);",
                mark,
                timeout=25,
            )
            if "error" in opened:
                msg = opened["error"].lower()
                self.close()
                if "not connected" in msg:
                    raise BrowserError("aside_profile_disconnected")
                raise BrowserError("aside_tab_unavailable")
            self._opened = True

    def _notify_locked(self, method):
        try:
            self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
            self._proc.stdin.flush()
        except OSError:
            raise BrowserError("aside_unavailable") from None

    def _rpc_locked(self, method, params, timeout=15):
        if self._proc is None or self._proc.poll() is not None:
            raise BrowserError("aside_unavailable")
        self._seq += 1
        rid = self._seq
        try:
            self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n")
            self._proc.stdin.flush()
        except OSError:
            raise BrowserError("aside_unavailable") from None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while b"\n" not in self._buffer:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([self._proc.stdout], [], [], left)[0]:
                    raise BrowserError("browser_timeout")
                chunk = os.read(self._proc.stdout.fileno(), 65536)
                if not chunk:
                    raise BrowserError("aside_unavailable")
                self._buffer.extend(chunk)
                if len(self._buffer) > MAX_WIRE:
                    raise BrowserError("aside_protocol_error")
            line, _, self._buffer = self._buffer.partition(b"\n")
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if isinstance(frame, dict) and frame.get("id") == rid:
                if "error" in frame:
                    raise BrowserError("aside_protocol_error")
                return frame.get("result") or {}
        raise BrowserError("browser_timeout")

    def _repl_locked(self, code, mark, timeout=15):
        res = self._rpc_locked(
            "tools/call",
            {"name": "repl", "arguments": {"code": code, "agent": "other", "title": self.title}},
            timeout=timeout + 2,
        )
        parts = [p.get("text", "") for p in (res.get("content") or []) if isinstance(p, dict) and p.get("type") == "text"]
        text = "\n".join(parts)
        for line in text.splitlines():
            if line.startswith(mark):
                return {"answer": line[len(mark):]}
        return {"error": text[:400]}

    def eval_fn(self, fn_src, arg=None, timeout=15):
        self.ensure_connected()
        with self._lock:
            mark = f"2api:{uuid.uuid4()}:"
            code = (
                "try { const v = await twoapiTab.evaluate("
                + fn_src + ", " + json.dumps(arg, ensure_ascii=False) + "); "
                "console.log(" + json.dumps(mark) + " + JSON.stringify({ok:true,value:v??null})); } "
                "catch (e) { console.log(" + json.dumps(mark) + " + JSON.stringify({ok:false})); }"
            )
            res = self._repl_locked(code, mark, timeout=timeout)
            if "answer" not in res:
                self.close()
                raise BrowserError("browser_disconnected")
            try:
                parsed = json.loads(res["answer"])
            except ValueError:
                raise BrowserError("browser_page_changed") from None
            if not parsed.get("ok"):
                raise BrowserError("browser_page_changed")
            return parsed.get("value")

    def run_body(self, body, timeout=15):
        self.ensure_connected()
        with self._lock:
            mark = f"2api:{uuid.uuid4()}:"
            code = (
                "try { const v = await (async () => { " + body + " })(); "
                "console.log(" + json.dumps(mark) + " + JSON.stringify({ok:true,value:v??null})); } "
                "catch (e) { console.log(" + json.dumps(mark) + " + JSON.stringify({ok:false})); }"
            )
            res = self._repl_locked(code, mark, timeout=timeout)
            if "answer" not in res:
                return {"ok": False}
            try:
                return json.loads(res["answer"])
            except ValueError:
                return {"ok": False}

    def close(self):
        proc, opened = self._proc, self._opened
        self._proc = None
        self._opened = False
        if proc is None:
            return
        if proc.poll() is None and opened and proc.stdin:
            with suppress(Exception):
                proc.stdin.write(json.dumps({
                    "jsonrpc": "2.0", "id": "2api-close", "method": "tools/call",
                    "params": {"name": "repl", "arguments": {
                        "code": 'if (typeof twoapiTab !== "undefined") await closeTab(twoapiTab);',
                        "agent": "other", "title": self.title,
                    }},
                }) + "\n")
                proc.stdin.flush()
                proc.stdin.close()
        with suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=2)
        if proc.poll() is None:
            with suppress(OSError):
                proc.terminate()
                proc.wait(timeout=2)
        if proc.poll() is None:
            with suppress(OSError):
                proc.kill()
                proc.wait(timeout=1)
        for stream in (proc.stdin, proc.stdout):
            if stream:
                with suppress(OSError):
                    stream.close()


@dataclass(frozen=True, slots=True)
class BrowserTarget:
    transport: str  # "aside" or "cdp"
    account: str = DEFAULT_ACCOUNT
    url: str = DEFAULT_URL
    aside_profile: str | None = None
    chrome_profile: str | None = None
    cdp_port: int = DEFAULT_CDP_PORT


class BrowserBridge:
    """Thread-confined Web/Browser driver for Pickle over Aside MCP or Chrome CDP."""

    def __init__(self, target: BrowserTarget, home: Path):
        if target.transport not in ("aside", "cdp"):
            raise BrowserError("unknown_browser_transport")
        if not valid_account(target.account):
            raise BrowserError("invalid_account")
        self.url = provider_url(target.url)
        self.target = BrowserTarget(
            transport=target.transport,
            account=target.account,
            url=self.url,
            aside_profile=target.aside_profile,
            chrome_profile=target.chrome_profile,
            cdp_port=target.cdp_port or DEFAULT_CDP_PORT,
        )
        if target.transport == "aside":
            if not isinstance(target.aside_profile, str) or not ASIDE_PROFILE.fullmatch(target.aside_profile):
                raise BrowserError("aside_profile_refused")
            cmd = aside_command()
            if not cmd:
                raise BrowserError("aside_missing")
            self._session = _AsideSession(cmd, target.aside_profile, self.url)
            self.attached = ("aside", target.aside_profile)
        else:
            if not validate_cdp_port(self.target.cdp_port):
                raise BrowserError("invalid_cdp_port")
            if target.chrome_profile is not None and not CHROME_PROFILE.fullmatch(target.chrome_profile):
                raise BrowserError("chrome_profile_refused")
            self._session = _CDPSession(self.target.cdp_port, self.url)
            self.attached = ("cdp", target.chrome_profile or f"port-{self.target.cdp_port}")
        self.home = Path(home).resolve()
        self.profile_path = self.home / "browser" / target.account
        private_directory(self.home)
        private_directory(self.home / "browser")
        private_directory(self.profile_path)
        self.receipt_path = self.profile_path / "receipt.json"
        self._turn = threading.Lock()

    def binding_id(self) -> str:
        payload = {
            "provider": PROVIDER,
            "transport": self.target.transport,
            "account": self.target.account,
            "url": self.url,
            "aside_profile": self.target.aside_profile if self.target.transport == "aside" else None,
            "chrome_profile": self.target.chrome_profile if self.target.transport == "cdp" else None,
            "cdp_port": self.target.cdp_port if self.target.transport == "cdp" else None,
        }
        return self.target.transport + ":" + hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def _write_receipt(self, data: dict) -> None:
        fd, name = tempfile.mkstemp(prefix=".receipt-", dir=self.profile_path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False)
                fp.flush()
                os.fsync(fp.fileno())
            os.chmod(name, 0o600)
            os.replace(name, self.receipt_path)
            directory = os.open(self.profile_path, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _read_receipt(self) -> dict | None:
        try:
            value = json.loads(self.receipt_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise BrowserError("browser_receipt_invalid") from None
        if not isinstance(value, dict) or not isinstance(value.get("job_id"), str):
            raise BrowserError("browser_receipt_invalid")
        return value

    def observe(self) -> web_turn.Observation:
        return self._snapshot(public=True)

    def _snapshot(self, *, public: bool = False) -> web_turn.Observation:
        raw = self._session.eval_fn(web_turn.INSPECT, None, timeout=15)
        if (not isinstance(raw, dict) or "texts" not in raw or "has_composer" not in raw
                or any(type(raw[key]) is not bool for key in ("app_open", "has_composer", "busy", "draft", "finished")
                       if key in raw)
                or any(not isinstance(raw[key], list) or not all(isinstance(v, str) for v in raw[key])
                       for key in ("texts", "buttons", "guards") if key in raw)):
            raise BrowserError("browser_page_changed")
        url = raw.get("url", self.url)
        if provider_url(url) != self.url:
            raise BrowserError("browser_page_changed")
        if raw.get("failed"):
            raise BrowserError("browser_page_changed")
        if "turns" in raw and (not isinstance(raw["turns"], list) or any(
                not isinstance(turn, list) or len(turn) != 2 or not all(isinstance(v, str) for v in turn)
                for turn in raw["turns"])):
            raise BrowserError("browser_page_changed")
        texts, buttons = raw["texts"], raw.get("buttons", [])
        code, ready, approval = classify_texts(
            raw.get("guards", [*texts, *buttons]),
            has_composer=bool(raw.get("has_composer")),
            app_open=bool(raw.get("app_open", True)),
            busy=bool(raw.get("busy", False)),
        )
        if ready and raw.get("draft"):
            code, ready = "browser_draft_present", False
        if code == "device_composer_unavailable":
            code = "browser_composer_unavailable"
        elif code == "device_provider_busy":
            code = "browser_provider_busy"
        return {
            "ready": ready,
            "code": code,
            "provider": PROVIDER,
            "transport": self.target.transport,
            "url": url,
            **({} if public else {"turns": raw.get("turns"), "guards": raw.get("guards", []),
                                  "finished": raw.get("finished") is True, "generating": raw.get("busy") is True}),
            "title": raw.get("title", ""),
            "has_composer": bool(raw.get("has_composer")),
            "approval_prompt": approval,
            "texts": texts[-20:],
            "buttons": buttons[:20],
        }

    def status(self) -> web_turn.Summary:
        try:
            seen = self.observe()
            return {
                "ready": seen["ready"],
                "code": seen["code"],
                "provider": PROVIDER,
                "transport": self.target.transport,
                "approval_prompt": seen.get("approval_prompt"),
            }
        except (BrowserError, OSError) as exc:
            return {
                "ready": False,
                "code": exc.code if isinstance(exc, BrowserError) else "browser_disconnected",
                "provider": PROVIDER,
                "transport": self.target.transport,
            }

    def sight(self) -> web_turn.Summary:
        if isinstance(self._session, _AsideSession):
            self._session.run_body("await twoapiTab.bringToFront(); return true;", timeout=5)
        return self.status()

    def show(self, reason: str = "") -> bool:
        try:
            if isinstance(self._session, _AsideSession):
                self._session.run_body(
                    "if (typeof handOff === 'function') await handOff(twoapiTab, { reason: "
                    + json.dumps(reason or "") + " }); else await twoapiTab.bringToFront(); return true;",
                    timeout=10,
                )
            else:
                self._session.eval_fn("() => { window.focus(); return true; }", None, timeout=5)
            return True
        except BrowserError:
            return False

    def control(self, action: str) -> web_turn.Observation:
        if not self._turn.acquire(blocking=False):
            raise BrowserError("browser_provider_busy")
        try:
            return self._navigate(action)
        finally:
            self._turn.release()

    def _navigate(self, action: str) -> web_turn.Observation:
        allowed = ("open_app", "refresh", "scroll_up", "scroll_down")
        if action not in allowed:
            raise BrowserError("device_action_forbidden")
        try:
            if action == "open_app":
                if isinstance(self._session, _AsideSession):
                    self._session.run_body(f"await twoapiTab.goto({json.dumps(self.url)}, {{ timeout: 15000 }}); return true;", timeout=18)
                else:
                    self._session.call("Page.navigate", {"url": self.url}, timeout=15)
            elif action == "refresh":
                self._session.eval_fn("() => { location.reload(); return true; }", None, timeout=10)
            elif action == "scroll_up":
                self._session.eval_fn("() => { window.scrollBy(0, -480); return true; }", None, timeout=10)
            elif action == "scroll_down":
                self._session.eval_fn("() => { window.scrollBy(0, 480); return true; }", None, timeout=10)
        except OSError:
            raise BrowserError("browser_disconnected") from None
        return self.observe()

    def ask(self, job_id: str, prompt: str, wait: int = 120,
            cancel_event: threading.Event | None = None) -> tuple[str, str | None]:
        """Deliver one prompt with a private single-send receipt over Aside MCP or Chrome CDP."""
        deadline = time.monotonic() + max(1, wait)
        if not self._turn.acquire(blocking=False):
            return "failed", None
        try:
            try:
                existing = self._read_receipt()
            except BrowserError:
                return "uncertain", None
            fingerprint = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            if existing and existing.get("job_id") == job_id:
                if existing.get("fingerprint") != fingerprint or existing.get("binding") != self.binding_id():
                    return "uncertain", None
                if existing.get("outcome") == "completed" and existing.get("output"):
                    return "completed", existing["output"]
                return "uncertain", None
            try:
                before = self._snapshot()
            except BrowserError as exc:
                if exc.code in ("login_required", "quota_exhausted"):
                    return exc.code, None
                return "failed", None
            if not before["ready"]:
                code = before["code"]
                if code in ("quota_exhausted", "login_required"):
                    return code, None
                return "failed", None
            if time.monotonic() >= deadline or (cancel_event is not None and cancel_event.is_set()):
                return "failed", None
            reply = native_input.Reply(before, prompt)
            revision = json.dumps([before["url"], before["turns"], before["guards"]],
                                  ensure_ascii=False, separators=(",", ":"))
            identity = {"job_id": job_id, "fingerprint": fingerprint, "binding": self.binding_id()}
            claim = self.profile_path / (".sent-" + hashlib.sha256(job_id.encode()).hexdigest())
            try:
                claim.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                return "uncertain", None
            self._write_receipt({**identity, "state": "dispatched", "started_at": int(time.time())})
            try:
                sent = self._session.eval_fn(web_turn.SEND, {
                    "text": prompt, "revision": revision, "url": before["url"],
                }, timeout=15)
            except BrowserError as exc:
                if exc.code == "browser_composer_unavailable":
                    return "failed", None
                return "uncertain", None
            if not isinstance(sent, dict) or sent.get("ok") is not True:
                if isinstance(sent, dict) and sent.get("code") in ("browser_composer_unavailable", "browser_page_changed"):
                    return "failed", None
                return "uncertain", None

            while time.monotonic() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    return "uncertain", None
                time.sleep(0.5)
                try:
                    snap = self._snapshot()
                except BrowserError:
                    return "uncertain", None
                if snap["code"] in ("quota_exhausted", "login_required"):
                    return snap["code"], None
                if time.monotonic() >= deadline or (cancel_event is not None and cancel_event.is_set()):
                    return "uncertain", None
                if snap["code"] not in ("ready", "browser_provider_busy") or snap["url"] != before["url"]:
                    return "uncertain", None
                if snap["code"] == "browser_provider_busy" and not snap.get("generating"):
                    snap["has_composer"] = False
                result = reply.observe(snap)
                if result is not None:
                    outcome, output = result
                    if outcome == "completed":
                        self._write_receipt({**identity, "state": "finished",
                                             "outcome": outcome, "output": output})
                    return result
            return "uncertain", None
        except (OSError, UnicodeError):
            return "uncertain", None
        finally:
            self._turn.release()

    def close(self) -> None:
        self._session.close()
