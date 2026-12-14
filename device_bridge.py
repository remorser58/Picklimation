"""Local macOS accessibility and Android ADB / DroidPod bridge for Pickle (com.pickle.client).

Prompts travel over stdin/JSON pipes, never process argv. The bridge never clicks
payment, booking, subscription-cancel, or call-confirmation approvals automatically.
"""
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

from ledger import DEFAULT_ACCOUNT, valid_account


APP_NAME = "Pickle"
MACOS_BUNDLE_ID = "com.pickle.client"
ANDROID_PACKAGE = "com.pickle.client"
DEFAULT_MACOS_APP = "/Applications/Pickle.app"
MAX_WIRE = 1024 * 1024
DEVICE_SERIAL = re.compile(r"[A-Za-z0-9._:-]{1,64}")
ADB_SAFE_CHARS = re.compile(r"[^\x20-\x7e]")

APPROVAL_MARKERS = (
    "결제 확인", "결제 진행", "예약 확정", "예매 진행", "구독 해지 진행",
    "전화 연결 확인", "통화 승인", "승인 요청", "승인하기", "결제하기",
    "Confirm payment", "Approve action", "Confirm purchase", "Place order",
)
QUOTA_MARKERS = (
    "오늘 무료 한도", "한도 초과", "사용량 한도", "한도를 모두 사용",
    "Usage limit reached", "Daily limit reached", "Upgrade to continue",
)
LOGIN_MARKERS = (
    "로그인이 필요", "전화번호 인증", "계정 로그인", "카카오로 시작하기",
    "Apple로 로그인", "Google로 계속하기", "Sign in to Pickle", "Sign in",
)
THINKING_MARKERS = ("생각 중", "답변 작성 중", "입력 중", "처리 중", "Thinking", "Generating", "Working...")


class DeviceError(Exception):
    """Operational error with a stable machine code and no secrets in the text."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or path.resolve() != path):
        raise DeviceError("device_directory_refused")


def _read_secret(path_str):
    path = Path(path_str).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise DeviceError("droidpod_key_invalid")
    try:
        parent = path.parent.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid()
                or parent.st_mode & 0o077):
            raise DeviceError("droidpod_key_invalid")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fp:
            st = os.fstat(fp.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                    or st.st_mode & 0o077 or st.st_nlink != 1 or st.st_size > 4096):
                raise DeviceError("droidpod_key_invalid")
            token = fp.read(4097).strip()
        if not token or not re.fullmatch(rb"[!-~]{1,4096}", token):
            raise DeviceError("droidpod_key_invalid")
        return token.decode("ascii")
    except DeviceError:
        raise
    except (OSError, UnicodeError):
        raise DeviceError("droidpod_key_invalid") from None


def osascript_path():
    if sys.platform != "darwin":
        return None
    found = shutil.which("osascript")
    return str(Path(found).absolute()) if found else None


def adb_path():
    found = shutil.which("adb")
    return str(Path(found).absolute()) if found else None


def validate_droidpod_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
    except (ValueError, TypeError):
        return False
    return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
            and not parsed.username and not parsed.password
            and (parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost")))


def macos_app_exists(app_path):
    p = Path(app_path or DEFAULT_MACOS_APP).expanduser()
    return p.exists() and (p.is_dir() or os.access(p, os.X_OK))


def classify_texts(texts, *, has_composer=True, app_open=True, logged_in=True, busy=False):
    joined = "\n".join(t for t in texts if isinstance(t, str))
    for marker in APPROVAL_MARKERS:
        if marker.casefold() in joined.casefold():
            return "action_approval_required", False, marker
    for marker in LOGIN_MARKERS:
        if marker.casefold() in joined.casefold():
            return "login_required", False, None
    if not logged_in:
        return "login_required", False, None
    for marker in QUOTA_MARKERS:
        if marker.casefold() in joined.casefold():
            return "quota_exhausted", False, None
    if not app_open:
        return "device_app_not_running", False, None
    if busy or any(m.casefold() in joined.casefold() for m in THINKING_MARKERS):
        return "device_provider_busy", False, None
    if not has_composer:
        return "device_composer_unavailable", False, None
    return "ready", True, None


_JXA_INSPECT = r"""
ObjC.import("Foundation");
const SystemEvents = Application("System Events");
const bundleId = %BUNDLE_ID%;
const appName = %APP_NAME%;
function run() {
  const procs = SystemEvents.processes.whose({bundleIdentifier: bundleId})();
  const proc = procs.length ? procs[0] : (SystemEvents.processes.byName(appName).exists() ? SystemEvents.processes.byName(appName) : null);
  if (!proc) {
    return JSON.stringify({app_open: false, has_composer: false, texts: [], buttons: []});
  }
  const winCount = proc.windows.length;
  if (winCount === 0) {
    return JSON.stringify({app_open: true, has_window: false, has_composer: false, texts: [], buttons: []});
  }
  const win = proc.windows[0];
  const texts = [];
  const buttons = [];
  let hasComposer = false;
  try {
    for (const el of win.entireContents()) {
      const role = el.role();
      if (role === "AXStaticText" || role === "AXTextView") {
        const val = el.value() || el.description() || el.title();
        if (val && typeof val === "string") texts.push(val.slice(0, 4000));
      } else if (role === "AXButton") {
        const name = el.name() || el.title() || el.description();
        if (name && typeof name === "string") buttons.push(name);
      } else if ((role === "AXTextArea" || role === "AXTextField") && el.enabled()) {
        hasComposer = true;
      }
    }
  } catch (e) {}
  return JSON.stringify({
    app_open: true,
    has_window: true,
    has_composer: hasComposer,
    texts: texts.slice(-80),
    buttons: buttons.slice(0, 40),
    window_title: String(win.name() || "")
  });
}
"""

_JXA_SEND = r"""
ObjC.import("Foundation");
const SystemEvents = Application("System Events");
const bundleId = %BUNDLE_ID%;
const appName = %APP_NAME%;
const raw = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const promptText = $.NSString.alloc.initWithDataEncoding(raw, $.NSUTF8StringEncoding).js;
function run() {
  const procs = SystemEvents.processes.whose({bundleIdentifier: bundleId})();
  const proc = procs.length ? procs[0] : SystemEvents.processes.byName(appName);
  if (!proc || proc.windows.length === 0) {
    return JSON.stringify({ok: false, code: "device_app_not_running"});
  }
  const win = proc.windows[0];
  let composer = null;
  for (const el of win.entireContents()) {
    const role = el.role();
    if ((role === "AXTextArea" || role === "AXTextField") && el.enabled()) {
      composer = el;
    }
  }
  if (!composer) {
    return JSON.stringify({ok: false, code: "device_composer_unavailable"});
  }
  composer.focused = true;
  composer.value = promptText;
  delay(0.15);
  let sent = false;
  for (const el of win.entireContents()) {
    if (el.role() === "AXButton" && el.enabled()) {
      const label = String(el.name() || el.title() || el.description() || "").toLowerCase();
      if (label.includes("send") || label.includes("보내") || label.includes("전송")) {
        el.click();
        sent = true;
        break;
      }
    }
  }
  if (!sent) {
    SystemEvents.keyCode(36);
  }
  return JSON.stringify({ok: true});
}
"""


@dataclass(frozen=True)
class DeviceTarget:
    transport: str  # "macos" or "droid"
    account: str = DEFAULT_ACCOUNT
    app_path: str = DEFAULT_MACOS_APP
    bundle_id: str = MACOS_BUNDLE_ID
    android_package: str = ANDROID_PACKAGE
    adb_serial: str | None = None
    droidpod_url: str | None = None
    droidpod_key_file: str | None = None


class DeviceBridge:
    """Thread-confined UI driver for one Pickle desktop or Android target."""

    def __init__(self, target: DeviceTarget, home: Path):
        if target.transport not in ("macos", "droid"):
            raise DeviceError("unknown_device_transport")
        if not valid_account(target.account):
            raise DeviceError("invalid_account")
        self.target = target
        self.home = Path(home).resolve()
        self.state_dir = self.home / "device" / target.account
        private_directory(self.home)
        private_directory(self.home / "device")
        private_directory(self.state_dir)
        self.receipt_path = self.state_dir / "receipt.json"

    def binding_id(self) -> str:
        payload = {
            "provider": "picklimation",
            "transport": self.target.transport,
            "account": self.target.account,
            "app_path": self.target.app_path if self.target.transport == "macos" else None,
            "adb_serial": self.target.adb_serial if self.target.transport == "droid" else None,
            "droidpod_url": self.target.droidpod_url if self.target.transport == "droid" else None,
        }
        return self.target.transport + ":" + hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def _run_jxa(self, script: str, stdin_bytes: bytes = b"", timeout: int = 15) -> dict:
        osa = osascript_path()
        if not osa:
            raise DeviceError("macos_automation_unsupported")
        rendered = (script
                    .replace("%BUNDLE_ID%", json.dumps(self.target.bundle_id))
                    .replace("%APP_NAME%", json.dumps(APP_NAME)))
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=True,
                                         dir=self.state_dir) as tmp:
            tmp.write(rendered)
            tmp.flush()
            try:
                proc = subprocess.run([osa, "-l", "JavaScript", tmp.name],
                                      input=stdin_bytes, capture_output=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise DeviceError("device_timeout") from None
            except OSError:
                raise DeviceError("macos_automation_unsupported") from None
        err = proc.stderr.decode("utf-8", "replace")
        if proc.returncode != 0:
            low = err.lower()
            if "assistive" in low or "-25211" in low or "-1719" in low:
                raise DeviceError("macos_accessibility_denied")
            if "-1743" in low or "not authorized" in low:
                raise DeviceError("macos_automation_denied")
            raise DeviceError("device_unavailable")
        try:
            data = json.loads(proc.stdout.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, UnicodeError):
            raise DeviceError("device_protocol_error") from None

    def _droidpod_call(self, tool_name: str, arguments: dict | None = None, timeout: int = 15) -> dict:
        url = self.target.droidpod_url
        if not url or not validate_droidpod_url(url) or not self.target.droidpod_key_file:
            raise DeviceError("droidpod_not_configured")
        token = _read_secret(self.target.droidpod_key_file)
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/mcp"
        if parsed.query:
            path += "?" + parsed.query
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": tool_name, "arguments": arguments or {}}}).encode()
        conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port, timeout=timeout)
        try:
            conn.request("POST", path, body=body, headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            })
            res = conn.getresponse()
            raw = res.read(MAX_WIRE + 1)
            if res.status in (401, 403):
                raise DeviceError("droidpod_unauthorized")
            if res.status != 200 or len(raw) > MAX_WIRE:
                raise DeviceError("droidpod_unavailable")
            reply = json.loads(raw.decode("utf-8"))
            if isinstance(reply, dict) and "result" in reply:
                content = reply["result"].get("content", [])
                if content and isinstance(content[0], dict) and isinstance(content[0].get("text"), str):
                    with suppress(ValueError):
                        return json.loads(content[0]["text"])
                    return {"texts": [content[0]["text"]]}
                return reply["result"]
            return reply if isinstance(reply, dict) else {}
        except DeviceError:
            raise
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            raise DeviceError("droidpod_unavailable") from None
        finally:
            conn.close()

    def _adb_cmd(self, *args, timeout: int = 12) -> bytes:
        adb = adb_path()
        if not adb:
            raise DeviceError("adb_missing")
        cmd = [adb]
        if self.target.adb_serial:
            if not DEVICE_SERIAL.fullmatch(self.target.adb_serial):
                raise DeviceError("invalid_device_serial")
            cmd += ["-s", self.target.adb_serial]
        cmd.extend(args)
        try:
            res = subprocess.run(cmd, shell=False, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            raise DeviceError("adb_unavailable") from None
        if res.returncode != 0:
            raise DeviceError("adb_unavailable")
        return res.stdout

    @staticmethod
    def _parse_ui_xml(raw_xml: bytes) -> dict:
        try:
            root = ET.fromstring(raw_xml)
        except ET.ParseError:
            raise DeviceError("device_protocol_error") from None
        texts, buttons, has_composer = [], [], False
        composer_bounds = None
        send_bounds = None
        packages = set()
        for node in root.iter("node"):
            pkg = node.attrib.get("package", "")
            if pkg:
                packages.add(pkg)
            cls = node.attrib.get("class", "")
            txt = (node.attrib.get("text") or "").strip()
            desc = (node.attrib.get("content-desc") or "").strip()
            bounds = node.attrib.get("bounds", "")
            clickable = node.attrib.get("clickable") == "true"
            enabled = node.attrib.get("enabled", "true") == "true"
            if cls.endswith("EditText") and enabled:
                has_composer = True
                composer_bounds = bounds
            elif txt:
                texts.append(txt[:4000])
            label = desc or txt
            if (cls.endswith("Button") or clickable) and label and enabled:
                buttons.append(label)
                if any(k in label.lower() for k in ("send", "전송", "보내기")):
                    send_bounds = bounds
        return {
            "packages": sorted(packages),
            "texts": texts[-80:],
            "buttons": buttons[:40],
            "has_composer": has_composer,
            "composer_bounds": composer_bounds,
            "send_bounds": send_bounds,
        }

    @staticmethod
    def _center(bounds: str) -> tuple[int, int] | None:
        m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
        if not m:
            return None
        x1, y1, x2, y2 = map(int, m.groups())
        return (x1 + x2) // 2, (y1 + y2) // 2

    def observe(self) -> dict:
        """Read current safe UI state and visible message texts without typing or clicking approvals."""
        if self.target.transport == "macos":
            if not macos_app_exists(self.target.app_path):
                return {"ready": False, "code": "device_app_not_installed", "provider": "picklimation",
                        "transport": "macos", "texts": [], "buttons": [], "approval_prompt": None}
            raw = self._run_jxa(_JXA_INSPECT)
            texts = raw.get("texts", [])
            code, ready, approval = classify_texts(
                [*texts, *raw.get("buttons", [])],
                has_composer=bool(raw.get("has_composer")),
                app_open=bool(raw.get("app_open")),
            )
            return {
                "ready": ready,
                "code": code,
                "provider": "picklimation",
                "transport": "macos",
                "window_title": raw.get("window_title", ""),
                "has_composer": bool(raw.get("has_composer")),
                "approval_prompt": approval,
                "texts": texts[-20:],
                "buttons": raw.get("buttons", [])[:20],
            }

        if self.target.droidpod_url:
            raw = self._droidpod_call("screen_read", {"package": self.target.android_package})
            texts = raw.get("texts", [])
            buttons = raw.get("buttons", [])
            code, ready, approval = classify_texts(
                [*texts, *buttons],
                has_composer=raw.get("has_composer", True),
                app_open=raw.get("app_open", True),
                logged_in=raw.get("logged_in", True),
                busy=bool(raw.get("busy", False)),
            )
            return {
                "ready": ready,
                "code": code,
                "provider": "picklimation",
                "transport": "droid",
                "via": "droidpod",
                "has_composer": bool(raw.get("has_composer", True)),
                "approval_prompt": approval,
                "texts": texts[-20:],
                "buttons": buttons[:20],
            }

        state = self._adb_cmd("get-state").decode("utf-8", "replace").strip()
        if state != "device":
            return {"ready": False, "code": "adb_unavailable", "provider": "picklimation",
                    "transport": "droid", "via": "adb", "texts": [], "buttons": [], "approval_prompt": None}
        self._adb_cmd("shell", "uiautomator", "dump", "/sdcard/picklimation_ui.xml")
        xml_bytes = self._adb_cmd("exec-out", "cat", "/sdcard/picklimation_ui.xml")
        parsed = self._parse_ui_xml(xml_bytes)
        in_app = self.target.android_package in parsed["packages"]
        code, ready, approval = classify_texts(
            [*parsed["texts"], *parsed["buttons"]],
            has_composer=parsed["has_composer"],
            app_open=in_app,
        )
        return {
            "ready": ready,
            "code": code,
            "provider": "picklimation",
            "transport": "droid",
            "via": "adb",
            "in_foreground": in_app,
            "has_composer": parsed["has_composer"],
            "composer_bounds": parsed["composer_bounds"],
            "send_bounds": parsed["send_bounds"],
            "approval_prompt": approval,
            "texts": parsed["texts"][-20:],
            "buttons": parsed["buttons"][:20],
        }

    def status(self) -> dict:
        try:
            seen = self.observe()
            return {
                "ready": seen["ready"],
                "code": seen["code"],
                "provider": "picklimation",
                "transport": self.target.transport,
                "approval_prompt": seen.get("approval_prompt"),
            }
        except DeviceError as exc:
            return {
                "ready": False,
                "code": exc.code,
                "provider": "picklimation",
                "transport": self.target.transport,
            }

    def control(self, action: str) -> dict:
        """Safe non-destructive navigation actions only. Never confirms purchases, reservations or calls."""
        allowed = ("open_app", "refresh", "scroll_up", "scroll_down")
        if action not in allowed:
            raise DeviceError("device_action_forbidden")
        if self.target.transport == "macos":
            if action == "open_app":
                if sys.platform != "darwin":
                    raise DeviceError("macos_automation_unsupported")
                if not macos_app_exists(self.target.app_path):
                    raise DeviceError("device_app_not_installed")
                subprocess.run(["open", self.target.app_path], shell=False, check=False,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            elif action in ("scroll_up", "scroll_down"):
                delta = 5 if action == "scroll_up" else -5
                self._run_jxa(f'Application("System Events").keyCode({126 if delta > 0 else 125}); JSON.stringify({{ok: true}});')
            return self.observe()
        if self.target.droidpod_url:
            if action == "open_app":
                self._droidpod_call("launch_app", {"package": self.target.android_package})
            elif action in ("scroll_up", "scroll_down"):
                self._droidpod_call("scroll", {"direction": "up" if action == "scroll_up" else "down"})
            return self.observe()
        if action == "open_app":
            self._adb_cmd("shell", "monkey", "-p", self.target.android_package, "-c",
                          "android.intent.category.LAUNCHER", "1")
        elif action == "scroll_down":
            self._adb_cmd("shell", "input", "swipe", "500", "1400", "500", "600", "250")
        elif action == "scroll_up":
            self._adb_cmd("shell", "input", "swipe", "500", "600", "500", "1400", "250")
        return self.observe()

    def _write_receipt(self, data: dict) -> None:
        encoded = (json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        fd, name = tempfile.mkstemp(prefix=".receipt-", dir=self.state_dir)
        try:
            with os.fdopen(fd, "wb") as fp:
                fp.write(encoded)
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

    def _dispatch_text(self, prompt: str, before: dict) -> None:
        if self.target.transport == "macos":
            res = self._run_jxa(_JXA_SEND, stdin_bytes=prompt.encode("utf-8"), timeout=20)
            if not res.get("ok"):
                raise DeviceError(res.get("code") or "device_unavailable")
            return
        if self.target.droidpod_url:
            res = self._droidpod_call("input_and_send", {"package": self.target.android_package, "text": prompt})
            if res.get("error"):
                raise DeviceError(str(res["error"]))
            return
        bounds = before.get("composer_bounds")
        center = self._center(bounds or "")
        if not center:
            raise DeviceError("device_composer_unavailable")
        self._adb_cmd("shell", "input", "tap", str(center[0]), str(center[1]))
        cleaned = ADB_SAFE_CHARS.sub(" ", prompt.replace("\n", " ")).strip() or "hello"
        # Pass text tokens cleanly via ADB arguments, never shell expansion.
        self._adb_cmd("shell", "input", "text", cleaned.replace(" ", "%s")[:1000])
        send_pt = self._center(before.get("send_bounds") or "")
        if send_pt:
            self._adb_cmd("shell", "input", "tap", str(send_pt[0]), str(send_pt[1]))
        else:
            self._adb_cmd("shell", "input", "keyevent", "66")

    def ask(self, job_id: str, prompt: str, wait: int = 120,
            cancel_event: threading.Event | None = None) -> tuple[str, str | None]:
        """Submit once using a private receipt so crashes never double-send into Pickle."""
        existing = self._read_receipt()
        if existing and existing.get("job_id") == job_id:
            if existing.get("outcome") == "completed" and existing.get("output"):
                return "completed", existing["output"]
            return "uncertain", None

        before = self.observe()
        if not before["ready"]:
            code = before["code"]
            if code in ("quota_exhausted", "login_required"):
                return code, None
            return "failed", None

        baseline = list(before.get("texts", []))
        self._write_receipt({"job_id": job_id, "state": "dispatched", "started_at": int(time.time())})
        try:
            self._dispatch_text(prompt, before)
        except DeviceError as exc:
            if exc.code in ("device_composer_unavailable", "device_app_not_running"):
                return "failed", None
            return "uncertain", None

        deadline = time.monotonic() + max(1, wait)
        last_candidate = None
        stable = 0
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return "uncertain", None
            time.sleep(0.6)
            snap = self.observe()
            if snap["code"] == "quota_exhausted":
                return "quota_exhausted", None
            if snap["code"] == "login_required":
                return "login_required", None
            current = [t for t in snap.get("texts", []) if t and t.strip()]
            added = current[len(baseline):] if current[:len(baseline)] == baseline else [
                t for t in current if t not in set(baseline) and t != prompt
            ]
            if snap["code"] == "device_provider_busy":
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

    def close(self) -> None:
        return None
