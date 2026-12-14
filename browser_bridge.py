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
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid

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


def chrome_root():
    """Return macOS Google Chrome user-data root."""
    return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"


def chrome_tools():
    """Return macOS Chrome AppleEvents helper binaries, or None off macOS."""
    if sys.platform != "darwin":
        return None
    tools = {name: shutil.which(tool) for name, tool in (("command", "osascript"), ("opener", "open"))}
    return {name: str(Path(found).absolute()) for name, found in tools.items()} if all(tools.values()) else None


def validate_cdp_port(port):
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def provider_url(url=None):
    target = url or DEFAULT_URL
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


_JS_INSPECT = r"""() => {
  const txt = el => (el && (el.innerText || el.textContent || el.value || '')).trim();
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden';
  };
  const texts = [];
  const seen = new Set();
  for (const el of document.querySelectorAll('main p, main div, main span, article, [role="listitem"], [role="dialog"] *')) {
    if (!visible(el) || el.children.length > 3) continue;
    const t = txt(el);
    if (t && t.length <= 4000 && !seen.has(t)) {
      seen.add(t);
      texts.push(t);
    }
  }
  const buttons = [];
  for (const b of document.querySelectorAll('button, [role="button"], a[role="button"]')) {
    if (!visible(b)) continue;
    const label = (b.getAttribute('aria-label') || txt(b)).trim();
    if (label) buttons.push(label.slice(0, 120));
  }
  const composer = [...document.querySelectorAll('textarea, [contenteditable="true"], input[type="text"]')]
    .find(el => visible(el) && !el.disabled && !el.readOnly);
  const busy = !!document.querySelector('[aria-busy="true"], [data-testid*="stop"], button[aria-label*="Stop"], button[aria-label*="중지"]');
  return {
    app_open: true,
    has_composer: !!composer,
    busy,
    url: location.href,
    title: document.title || '',
    texts: texts.slice(-80),
    buttons: buttons.slice(0, 40)
  };
}"""

_JS_SEND = r"""promptText => {
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
  };
  const composer = [...document.querySelectorAll('textarea, [contenteditable="true"], input[type="text"]')]
    .find(el => visible(el) && !el.disabled && !el.readOnly);
  if (!composer) return { ok: false, code: 'browser_composer_unavailable' };
  composer.focus();
  if (composer.tagName === 'TEXTAREA' || composer.tagName === 'INPUT') {
    const proto = composer.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(composer, promptText);
    else composer.value = promptText;
    composer.dispatchEvent(new Event('input', { bubbles: true }));
    composer.dispatchEvent(new Event('change', { bubbles: true }));
  } else {
    composer.textContent = promptText;
    composer.dispatchEvent(new InputEvent('input', { bubbles: true, data: promptText, inputType: 'insertText' }));
  }
  const sendBtn = [...document.querySelectorAll('button, [role="button"]')]
    .find(b => visible(b) && !b.disabled && /send|submit|전송|보내/i.test((b.getAttribute('aria-label') || b.innerText || '')));
  if (sendBtn) {
    sendBtn.click();
    return { ok: true, method: 'button' };
  }
  const form = composer.closest('form');
  if (form && typeof form.requestSubmit === 'function') {
    form.requestSubmit();
    return { ok: true, method: 'form' };
  }
  composer.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }));
  return { ok: true, method: 'enter' };
}"""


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
            chosen = next(
                (
                    p for p in pages
                    if isinstance(p, dict)
                    and p.get("type") == "page"
                    and isinstance(p.get("url"), str)
                    and any(h in p["url"] for h in ALLOWED_HOSTS)
                    and isinstance(p.get("webSocketDebuggerUrl"), str)
                ),
                None,
            )
            if chosen is None:
                try:
                    encoded = urllib.parse.quote(self.url, safe=":/?&=")
                    chosen = self._http("PUT", f"/json/new?{encoded}")
                    self._owned_target = True
                except BrowserError:
                    chosen = self._http("GET", "/json/new?" + urllib.parse.quote(self.url, safe=":/?&="))
                    self._owned_target = True
            ws_url = chosen.get("webSocketDebuggerUrl", "")
            parsed = urllib.parse.urlsplit(ws_url)
            if parsed.scheme != "ws" or parsed.hostname not in ("127.0.0.1", "localhost"):
                raise BrowserError("cdp_protocol_error")
            port = parsed.port or self.cdp_port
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
            except BaseException:
                sock.close()
                raise
            self._sock = sock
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

    def evaluate(self, expr, timeout=15):
        res = self.call(
            "Runtime.evaluate",
            {"expression": f"({expr})()", "returnByValue": True, "awaitPromise": True},
            timeout=timeout,
        )
        exc = res.get("exceptionDetails")
        if exc:
            raise BrowserError("browser_page_changed")
        value = (res.get("result") or {}).get("value")
        return value if isinstance(value, dict) else {}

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
            line = self._proc.stdout.readline()
            if not line:
                raise BrowserError("aside_unavailable")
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


@dataclass(frozen=True)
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
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _read_receipt(self) -> dict | None:
        if not self.receipt_path.exists():
            return None
        try:
            return json.loads(self.receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def observe(self) -> dict:
        raw = self._session.eval_fn(_JS_INSPECT, None, timeout=15)
        if not isinstance(raw, dict):
            raw = {}
        texts = [t for t in raw.get("texts", []) if isinstance(t, str)]
        buttons = [b for b in raw.get("buttons", []) if isinstance(b, str)]
        code, ready, approval = classify_texts(
            [*texts, *buttons],
            has_composer=bool(raw.get("has_composer")),
            app_open=bool(raw.get("app_open", True)),
            busy=bool(raw.get("busy", False)),
        )
        if code == "device_composer_unavailable":
            code = "browser_composer_unavailable"
        elif code == "device_provider_busy":
            code = "browser_provider_busy"
        return {
            "ready": ready,
            "code": code,
            "provider": PROVIDER,
            "transport": self.target.transport,
            "url": raw.get("url", self.url),
            "title": raw.get("title", ""),
            "has_composer": bool(raw.get("has_composer")),
            "approval_prompt": approval,
            "texts": texts[-20:],
            "buttons": buttons[:20],
        }

    def status(self) -> dict:
        try:
            seen = self.observe()
            return {
                "ready": seen["ready"],
                "code": seen["code"],
                "provider": PROVIDER,
                "transport": self.target.transport,
                "approval_prompt": seen.get("approval_prompt"),
            }
        except BrowserError as exc:
            return {
                "ready": False,
                "code": exc.code,
                "provider": PROVIDER,
                "transport": self.target.transport,
            }

    def sight(self) -> dict:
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

    def control(self, action: str) -> dict:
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
        except BrowserError:
            raise
        except Exception:
            raise BrowserError("device_unavailable") from None
        return self.observe()

    def ask(self, job_id: str, prompt: str, wait: int = 120,
            cancel_event: threading.Event | None = None) -> tuple[str, str | None]:
        """Deliver one prompt with a private single-send receipt over Aside MCP or Chrome CDP."""
        if not self._turn.acquire(blocking=False):
            return "failed", None
        try:
            existing = self._read_receipt()
            if existing and existing.get("job_id") == job_id:
                if existing.get("outcome") == "completed" and existing.get("output"):
                    return "completed", existing["output"]
                return "uncertain", None
            try:
                before = self.observe()
            except BrowserError as exc:
                if exc.code in ("login_required", "quota_exhausted"):
                    return exc.code, None
                return "failed", None
            if not before["ready"]:
                code = before["code"]
                if code in ("quota_exhausted", "login_required"):
                    return code, None
                return "failed", None
            baseline = list(before.get("texts", []))
            self._write_receipt({"job_id": job_id, "state": "dispatched", "started_at": int(time.time())})
            try:
                sent = self._session.eval_fn(_JS_SEND, prompt, timeout=15)
            except BrowserError as exc:
                if exc.code == "browser_composer_unavailable":
                    return "failed", None
                return "uncertain", None
            if not isinstance(sent, dict) or not sent.get("ok"):
                return ("failed", None) if (sent or {}).get("code") == "browser_composer_unavailable" else ("uncertain", None)

            deadline = time.monotonic() + max(1, wait)
            last_candidate = None
            stable = 0
            while time.monotonic() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    return "uncertain", None
                time.sleep(0.5)
                try:
                    snap = self.observe()
                except BrowserError:
                    return "uncertain", None
                if snap["code"] in ("quota_exhausted", "login_required"):
                    return snap["code"], None
                if snap["code"] == "action_approval_required":
                    return "uncertain", None
                current = [t for t in snap.get("texts", []) if t and t.strip()]
                added = current[len(baseline):] if current[:len(baseline)] == baseline else [
                    t for t in current if t not in set(baseline) and t != prompt
                ]
                if snap["code"] == "browser_provider_busy":
                    stable = 0
                    continue
                if added:
                    candidate = "\n".join(added)
                    if candidate == last_candidate:
                        stable += 1
                        if stable >= 2:
                            self._write_receipt({"job_id": job_id, "state": "finished",
                                                 "outcome": "completed", "output": candidate})
                            return "completed", candidate
                    else:
                        last_candidate = candidate
                        stable = 0
            return "uncertain", None
        finally:
            self._turn.release()

    def close(self) -> None:
        self._session.close()
