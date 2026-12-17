"""Local macOS accessibility and Android ADB / DroidPod bridge for Pickle (com.pickle.client).

Prompts travel over stdin/JSON pipes, never process argv. The bridge never clicks
payment, booking, subscription-cancel, or call-confirmation approvals automatically.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import base64
import fcntl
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
from typing import Final, Iterator, TypeAlias, TypedDict
import urllib.parse
import xml.etree.ElementTree as ET

from ledger import DEFAULT_ACCOUNT, OUTPUT_BYTES, valid_account
import native_input
import native_jxa


APP_NAME = "Pickle"
MACOS_BUNDLE_ID = "com.pickle.client"
ANDROID_PACKAGE = "com.pickle.client"
DEFAULT_MACOS_APP = "/Applications/Pickle.app"
MIRRORING_APP: Final = "/System/Applications/iPhone Mirroring.app"
MIRRORING_BUNDLE: Final = "com.apple.ScreenContinuity"
MAX_WIRE = 1024 * 1024
DEVICE_SERIAL = re.compile(r"[A-Za-z0-9._:-]{1,64}")
ADB_IME: Final = (b"com.android.adbkeyboard/.AdbIME", b"com.android.adbkeyboard/com.android.adbkeyboard.AdbIME")

APPROVAL_MARKERS = (
    "네이버페이로 결제", "Npay 결제", "본인 인증 요청", "인증을 진행해",
    "구매를 진행할까요", "주문을 진행할까요", "친구에게 전송", "공유할 정보를 선택", "정보 제공 동의",
    "선물 보내기 확인", "권한을 허용", "결제 확인", "결제 진행", "예약 확정", "예매 진행", "구독 해지", "예약 취소", "주문 확정",
    "전화 연결 확인", "통화 승인", "승인 요청", "승인하기", "결제하기", "통화 연결", "전화 걸기",
    "예약을 확정할까요", "구매하시겠어요", "결제할까요",
    "Confirm payment", "Approve action", "Confirm purchase", "Place order", "Confirm cancellation",
    "Confirm booking", "Confirm reservation", "Confirm order", "Confirm call", "Cancel subscription",
)
QUOTA_MARKERS = (
    "오늘의 이용 한도", "오늘 사용 가능한 횟수", "일일 사용 한도", "오늘 무료 한도", "한도 초과", "사용량 한도", "한도를 모두 사용",
    "Usage limit reached", "Daily limit reached", "Upgrade to continue",
)
LOGIN_MARKERS = (
    "로그인이 필요", "전화번호 인증", "계정 로그인", "카카오로 시작하기", "Apple로 로그인", "Google로 계속하기",
    "실명 인증이 필요", "초대 코드 입력", "초대가 필요", "서비스 이용 동의",
    "본인인증이 필요", "Sign in to Pickle", "Sign in",
)
THINKING_MARKERS = ("답변 생성 중", "작업 진행 중", "피클이 생각 중", "생각 중", "답변 작성 중", "입력 중", "처리 중", "Thinking", "Generating", "Working...",
                    "Stop generating", "Stop response", "생성 중지", "답변 중지", "작성 중지")
BUSY_CONTROLS: Final = ("stop", "중지", "중단", "생성중단", "응답중단", "응답중지")
APPROVAL_CONTROLS: Final = (
    "네이버페이", "npay결제하기", "구매하기", "주문하기", "동의하고계속", "동의하기", "허용",
    "본인인증", "인증하기", "공유하기", "선물보내기", "친구에게보내기", "예약확인", "전송승인",
    "결제", "주문", "구매", "승인", "확정", "예약하기", "송금", "전화걸기", "통화하기",
    "pay", "paynow", "purchase", "buy", "approve", "confirm", "call", "booknow", "transfer",
)


_JsonValue: TypeAlias = str | int | float | bool | None | list["_JsonValue"] | dict[str, "_JsonValue"]
_ToolResult: TypeAlias = dict[str, _JsonValue]


class _ObservationFields(native_input.Transcript, total=False):
    via: str
    window_title: str
    pid: int
    in_foreground: bool
    composer_bounds: str | None
    send_bounds: str | None
    composer_id: str | None
    composer_focused: bool


class _Status(TypedDict):
    ready: bool
    code: str
    provider: str
    transport: str


class _DeviceStatus(_Status, total=False):
    approval_prompt: str | None


class _Observation(_Status, _ObservationFields):
    approval_prompt: str | None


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


def validate_droidpod_url(url: str) -> bool:
    if not isinstance(url, str) or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        return (parsed.scheme in ("http", "https") and bool(parsed.hostname) and parsed.port != 0
                and parsed.username is None and not parsed.fragment and "\\" not in url
                and (parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost")))
    except ValueError:
        return False


def macos_app_exists(app_path):
    p = Path(app_path or DEFAULT_MACOS_APP).expanduser()
    return p.exists() and (p.is_dir() or os.access(p, os.X_OK))


def classify_texts(texts, *, has_composer=True, app_open=True, logged_in=True, busy=False):
    content = native_input.folded("\n".join(t for t in texts if isinstance(t, str)))
    for marker in APPROVAL_MARKERS:
        if native_input.folded(marker) in content:
            return "action_approval_required", False, marker
    if not logged_in or any(native_input.folded(m) in content for m in LOGIN_MARKERS):
        return "login_required", False, None
    if any(native_input.folded(m) in content for m in QUOTA_MARKERS):
        return "quota_exhausted", False, None
    if not app_open:
        return "device_app_not_running", False, None
    if busy or any(native_input.folded(m) in content for m in THINKING_MARKERS):
        return "device_provider_busy", False, None
    if not has_composer:
        return "device_composer_unavailable", False, None
    return "ready", True, None


@dataclass(frozen=True, slots=True)
class _Turn:
    """A cancelled or expired turn cannot start another device interaction."""

    deadline: float
    cancel: threading.Event | None

    def check(self) -> None:
        if (self.cancel and self.cancel.is_set()) or time.monotonic() >= self.deadline:
            raise DeviceError("device_timeout")


@dataclass(frozen=True, slots=True)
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
        if target.transport == "droid" and target.android_package != ANDROID_PACKAGE:
            raise DeviceError("invalid_device_binding")
        if target.transport == "macos" and target.bundle_id != MACOS_BUNDLE_ID:
            raise DeviceError("invalid_device_binding")
        self.target = target
        self._mirroring = target.transport == "macos" and Path(target.app_path or DEFAULT_MACOS_APP).resolve() == Path(MIRRORING_APP)
        self._bundle = MIRRORING_BUNDLE if self._mirroring else target.bundle_id
        self._adb_serial = target.adb_serial
        self._selection = threading.Lock()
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

    def _run_jxa(self, action: str, stdin_bytes: bytes = b"", before: _Observation | None = None) -> _ToolResult:
        osa = osascript_path()
        if not osa:
            raise DeviceError("macos_automation_unsupported")
        blocked = APPROVAL_MARKERS + LOGIN_MARKERS + QUOTA_MARKERS + THINKING_MARKERS
        config = {
            "action": action, "bundle": self._bundle,
            "mirroring": self._mirroring, "identity": ["피클", "pickle", "피클: 나만의 ai 에이전트", MACOS_BUNDLE_ID],
            "busy": BUSY_CONTROLS, "approvals": APPROVAL_CONTROLS, "appId": MACOS_BUNDLE_ID,
            "pid": (before or {}).get("pid"), "title": (before or {}).get("window_title"),
            "blocked": blocked, "spend": None,
            "send": native_input.SEND, "chat": native_input.CHAT, "foreign": native_input.FOREIGN,
            "assistant": native_input.ASSISTANT, "user": native_input.USER, "message": native_input.MESSAGE,
            "completed": native_input.RESPONSE_DONE,
        }
        rendered = native_jxa.JXA.replace("%CONFIG%", json.dumps(config))
        timeout = 20 if action == "send" else 15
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
            if len(proc.stdout) > MAX_WIRE:
                raise DeviceError("device_protocol_error")
            data = json.loads(proc.stdout.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, RecursionError):
            raise DeviceError("device_protocol_error") from None

    def _check_remote(self, data: dict) -> None:
        """Never turn tool errors, negative acknowledgements or an approval into UI data."""
        error = data.get("error")
        code = error.get("code") if isinstance(error, dict) else error
        if code is None or code is False:
            code = data.get("code")
        if code in ("action_approval_required", "quota_exhausted", "login_required",
                    "device_provider_busy", "device_composer_unavailable", "device_app_not_running"):
            raise DeviceError(code)
        if (data.get("approval_prompt") or data.get("requires_approval") or data.get("payment_required")):
            raise DeviceError("action_approval_required")
        if ((error is not None and error is not False) or data.get("isError", False) is not False
                or any(data.get(k, True) is not True for k in ("ok", "success", "sent"))
                or code not in (None, "ready", "ok")):
            raise DeviceError("droidpod_unavailable")

    def _tool_result(self, reply: dict, tool_name: str) -> _ToolResult:
        if (not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0"
                or type(reply.get("id")) is not int or reply["id"] != 1):
            raise DeviceError("device_protocol_error")
        self._check_remote(reply)
        result = reply.get("result")
        if not isinstance(result, dict):
            raise DeviceError("device_protocol_error")
        envelope = result
        if "structuredContent" in result:
            result = result["structuredContent"]
        elif "content" in result:
            content = result["content"]
            if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
                    or content[0].get("type") != "text" or not isinstance(content[0].get("text"), str)):
                raise DeviceError("device_protocol_error")
            result = json.loads(content[0]["text"])
        if not isinstance(result, dict) or any(result[k] != self.target.android_package
                                              for k in ("package", "foreground_package") if k in result):
            raise DeviceError("device_protocol_error")
        self._check_remote(result)
        if result is not envelope:
            self._check_remote(envelope)
        if tool_name == "screen_read":
            self._read_transcript(result)
        if tool_name != "screen_read" and not any(result.get(k) is True for k in ("ok", "sent", "success")):
            raise DeviceError("device_protocol_error")
        return result

    @staticmethod
    def _read_transcript(result: dict) -> None:
        """Only message records can identify a remote speaker and a final reply."""
        result.pop("turns", None)
        result.pop("finished", None)
        if "messages" not in result:
            return
        rows = result["messages"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise DeviceError("device_protocol_error")
        turns = [[row.get("role"), row.get("text", row.get("content"))] for row in rows]
        if not all(isinstance(v, str) for row in turns for v in row):
            raise DeviceError("device_protocol_error")
        result["turns"] = turns
        result["assistant_texts"] = [text for role, text in turns if role == "assistant"]
        if not rows or rows[-1]["role"] != "assistant":
            return
        last = rows[-1]
        status = last.get("status")
        flags = [last[k] for k in ("complete", "is_final", "done") if k in last]
        if any(type(value) is not bool for value in flags) or status not in (
                None, "completed", "complete", "done", "streaming", "partial", "in_progress"):
            raise DeviceError("device_protocol_error")
        if any(type(last[k]) is not bool for k in ("streaming", "partial", "generating") if k in last):
            raise DeviceError("device_protocol_error")
        if (status in ("streaming", "partial", "in_progress") or False in flags
                or any(last.get(k) for k in ("streaming", "partial", "generating"))):
            result["busy"] = True
        elif status is not None or True in flags:
            result["finished"] = True

    def _droidpod_call(self, tool_name: str, arguments: dict | None = None, timeout: int = 15) -> _ToolResult:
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
            return self._tool_result(json.loads(raw.decode("utf-8")), tool_name)
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise DeviceError("droidpod_unavailable") from None
        finally:
            conn.close()

    def _adb_cmd(self, *args: str, timeout: int = 12, stdin_bytes: bytes | None = None) -> bytes:
        adb = adb_path()
        if not adb:
            raise DeviceError("adb_missing")
        try:
            with self._selection:
                if self._adb_serial is None:
                    # Pin the default device once. A reconnect must not redirect a pending tap.
                    found = subprocess.run([adb, "get-serialno"], stdin=subprocess.DEVNULL,
                                           capture_output=True, timeout=timeout)
                    serial = found.stdout.strip().decode("ascii", "replace")
                    if found.returncode or serial == "unknown" or not DEVICE_SERIAL.fullmatch(serial):
                        raise DeviceError("adb_unavailable")
                    self._adb_serial = serial
                if not isinstance(self._adb_serial, str) or not DEVICE_SERIAL.fullmatch(self._adb_serial):
                    raise DeviceError("invalid_device_serial")
                cmd = [adb, "-s", self._adb_serial, *args]
            res = subprocess.run(cmd, shell=False, input=stdin_bytes, capture_output=True, timeout=timeout,
                                 stdin=subprocess.DEVNULL if stdin_bytes is None else None)
        except (OSError, subprocess.TimeoutExpired):
            raise DeviceError("adb_unavailable") from None
        if res.returncode != 0:
            raise DeviceError("adb_unavailable")
        return res.stdout

    def check_installation(self) -> None:
        """Read installation and input state without opening Pickle or changing the IME."""
        if self._adb_cmd("get-state").strip() != b"device":
            raise DeviceError("adb_unavailable")
        packages = self._adb_cmd("shell", "pm", "list", "packages", "--user", "current", ANDROID_PACKAGE)
        if b"package:" + ANDROID_PACKAGE.encode() not in (line.strip() for line in packages.splitlines()):
            raise DeviceError("device_app_not_installed")
        self._require_ime()

    def _require_ime(self) -> None:
        method = self._adb_cmd("shell", "settings", "--user", "current", "get", "secure", "default_input_method")
        if method.strip() not in ADB_IME:
            raise DeviceError("adb_unicode_input_required")

    def _android(self) -> native_input.AndroidScreen:
        """A failed dump must never expose the previous snapshot or its tap coordinates."""
        if self._adb_cmd("get-state").strip() != b"device":
            raise DeviceError("adb_unavailable")
        path = "/data/local/tmp/bridge-" + os.urandom(16).hex() + ".xml"
        try:
            self._adb_cmd("shell", "umask 077; uiautomator dump " + path)
            raw = self._adb_cmd("exec-out", "cat", path)
        finally:
            self._adb_cmd("shell", "rm", "-f", path)
        try:
            if len(raw) > MAX_WIRE:
                raise DeviceError("device_protocol_error")
            return native_input.android_screen(ET.fromstring(raw), self.target.android_package)
        except (ET.ParseError, ValueError, LookupError):
            raise DeviceError("device_protocol_error") from None

    def _screen(self, raw: dict | native_input.AndroidScreen, *, entered: str = "") -> _Observation:
        """Classify the complete screen before limiting the public observation."""
        flags = ("app_open", "has_composer", "ready", "logged_in", "busy", "streaming", "generating",
                 "partial", "has_draft", "complete", "done", "is_final", "in_foreground", "has_window")
        lists = ("texts", "buttons", "labels", "assistant_texts", "message_texts")
        if (not all(name in raw for name in ("app_open", "has_composer", "texts"))
                or any(not isinstance(raw[k], bool) for k in flags if k in raw)
                or any(not isinstance(raw[k], list) or any(not isinstance(s, str) for s in raw[k])
                       for k in lists if k in raw)):
            raise DeviceError("device_protocol_error")
        turns = raw.get("turns")
        if turns is not None and (not isinstance(turns, list) or any(
                not isinstance(row, list) or len(row) != 2 or not all(isinstance(v, str) for v in row)
                for row in turns)):
            raise DeviceError("device_protocol_error")
        texts, buttons = raw["texts"], raw.get("buttons", [])
        busy = (any(raw.get(k) for k in ("busy", "streaming", "generating", "partial"))
                or any(raw.get(k) is False for k in ("complete", "done", "is_final"))
                or any(native_input.folded(b) in BUSY_CONTROLS for b in buttons))
        draft = raw.get("has_draft", False) or raw.get("composer_text", "") != entered
        code, ready, approval = classify_texts(
            [*texts, *buttons, *raw.get("labels", []), *raw.get("assistant_texts", [])],
            has_composer=raw["has_composer"] and not draft and raw.get("ready", True),
            app_open=raw["app_open"] and raw.get("in_foreground", True) and raw.get("has_window", True),
            logged_in=raw.get("logged_in", True),
            busy=busy,
        )
        for button in buttons:
            label = native_input.folded(button)
            if label in APPROVAL_CONTROLS:
                code, ready, approval = "action_approval_required", False, label
                break
        seen: _Observation = {
            "ready": ready, "code": code, "provider": "picklimation", "transport": self.target.transport,
            "has_composer": raw["has_composer"], "approval_prompt": approval, "texts": texts[-20:],
            "buttons": buttons[:20], "has_draft": draft,
            "turns": turns, "busy": code == "device_provider_busy", "finished": raw.get("finished") is True,
        }
        if "assistant_texts" in raw:
            seen["assistant_texts"] = raw["assistant_texts"][-20:]
        if "message_texts" in raw:
            seen["message_texts"] = raw["message_texts"][-20:]
        if self.target.transport == "macos":
            seen["window_title"] = raw.get("window_title", "")
            if "pid" in raw:
                seen["pid"] = raw["pid"]
        elif self.target.droidpod_url:
            seen["via"] = "droidpod"
        else:
            seen.update(via="adb", in_foreground=raw["app_open"], composer_bounds=raw["composer_bounds"],
                        send_bounds=raw["send_bounds"], composer_id=raw.get("composer_id"),
                        composer_focused=raw.get("composer_focused", False))
        return seen

    def observe(self) -> _Observation:
        """Return the bounded public view without the internal conversation history."""
        seen = self._observe_turn()
        seen.pop("turns", None)
        seen.pop("finished", None)
        seen.pop("busy", None)
        return seen

    def _observe_turn(self) -> _Observation:
        if self.target.transport == "macos":
            if not macos_app_exists(self.target.app_path):
                return {"ready": False, "code": "device_app_not_installed", "provider": "picklimation",
                        "transport": "macos", "texts": [], "buttons": [], "approval_prompt": None}
            return self._screen(self._run_jxa("inspect"))
        if self.target.droidpod_url:
            return self._screen(self._droidpod_call("screen_read", {"package": self.target.android_package}))
        return self._screen(self._android())

    def status(self) -> _DeviceStatus:
        try:
            seen = self.observe()
            if seen["ready"] and seen.get("via") == "adb":
                self._require_ime()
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

    @contextmanager
    def _turn(self) -> Iterator[None]:
        """Exclude navigation and other sends for this account through final readback."""
        fd = os.open(self.state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DeviceError("device_provider_busy") from None
            yield
        finally:
            os.close(fd)

    def control(self, action: str) -> _Observation:
        """Navigate only the selected app and keep navigation out of active turns."""
        if action == "refresh":
            return self.observe()
        if action not in ("open_app", "scroll_up", "scroll_down"):
            raise DeviceError("device_action_forbidden")
        with self._turn():
            launch = action == "open_app"
            if not launch:
                before = self.observe()
                if not before["ready"]:
                    raise DeviceError(before["code"])
            if self.target.transport == "macos":
                if launch:
                    if sys.platform != "darwin":
                        raise DeviceError("macos_automation_unsupported")
                    if not macos_app_exists(self.target.app_path):
                        raise DeviceError("device_app_not_installed")
                    try:
                        subprocess.run(["open", "-b", self._bundle],
                                       check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
                    except (OSError, subprocess.SubprocessError):
                        raise DeviceError("device_unavailable") from None
                elif self._run_jxa(action, before=before).get("ok") is not True:
                    raise DeviceError("device_action_forbidden")
            elif self.target.droidpod_url:
                args = {"package": self.target.android_package}
                if not launch:
                    args["direction"] = "up" if action == "scroll_up" else "down"
                self._droidpod_call("launch_app" if launch else "scroll", args)
            elif launch:
                self._adb_cmd("shell", "am", "start", "--user", "current", "-a", "android.intent.action.MAIN",
                              "-c", "android.intent.category.LAUNCHER", "-p", self.target.android_package)
            else:
                start, end = ("1400", "600") if action == "scroll_down" else ("600", "1400")
                self._adb_cmd("shell", "input", "swipe", "500", start, "500", end, "250")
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
        try:
            data = json.loads(self.receipt_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            raise DeviceError("device_protocol_error") from None
        if not isinstance(data, dict) or not isinstance(data.get("job_id"), str):
            raise DeviceError("device_protocol_error")
        return data

    def _checked_android(self, before: _Observation, expected: str = "") -> _Observation:
        raw = self._android()
        seen = self._screen(raw, entered=expected)
        if not seen["ready"]:
            raise DeviceError(seen["code"])
        if (raw["composer_id"] != before.get("composer_id") or not raw["composer_focused"]
                or seen.get("turns") != before.get("turns")):
            raise DeviceError("device_composer_unavailable")
        return seen

    def _dispatch_text(self, prompt: str, before: _Observation, turn: _Turn) -> None:
        turn.check()
        if self.target.transport == "macos":
            res = self._run_jxa("send", prompt.encode("utf-8"), before)
            if res.get("ok") is not True:
                raise DeviceError(res.get("code") or "device_unavailable")
            return
        if self.target.droidpod_url:
            self._droidpod_call("input_and_send", {"package": self.target.android_package, "text": prompt})
            return
        center = native_input.center(before.get("composer_bounds") or "")
        if center is None:
            raise DeviceError("device_composer_unavailable")
        if not before.get("composer_focused"):
            self._adb_cmd("shell", "input", "tap", str(center[0]), str(center[1]))
        self._require_ime()
        self._checked_android(before)
        turn.check()
        # No interpolation into the shell command and no keyboard, clipboard or Enter-key fallback.
        self._adb_cmd("shell", "-T", 'am broadcast --user current -p com.android.adbkeyboard '
                      '-a ADB_INPUT_B64 --es msg "$(cat)"', stdin_bytes=base64.b64encode(prompt.encode("utf-8")))
        filled = self._checked_android(before, prompt)
        send = native_input.center(filled.get("send_bounds") or "")
        if send is None or send == native_input.center(filled.get("composer_bounds") or ""):
            raise DeviceError("device_composer_unavailable")
        turn.check()
        self._adb_cmd("shell", "input", "tap", str(send[0]), str(send[1]))

    def _reply(self, prompt: str, before: _Observation, turn: _Turn) -> str:
        tracker = native_input.Reply(before, prompt)
        while True:
            turn.check()
            time.sleep(min(0.6, max(0, turn.deadline - time.monotonic())))
            turn.check()
            snap = self._observe_turn()
            turn.check()
            if snap["code"] not in ("ready", "device_provider_busy"):
                raise DeviceError(snap["code"])
            if any(before.get(k) != snap.get(k) for k in ("pid", "composer_id")):
                raise DeviceError("device_unavailable")
            result = tracker.observe(snap)
            if result is not None:
                outcome, answer = result
                if outcome != "completed" or not answer or "\0" in answer or len(answer.encode()) > OUTPUT_BYTES:
                    raise DeviceError("device_protocol_error")
                return answer

    def ask(self, job_id: str, prompt: str, wait: int = 120,
            cancel_event: threading.Event | None = None) -> tuple[str, str | None]:
        """Reserve the job before dispatch. Never repeat an unconfirmed effect."""
        turn = _Turn(time.monotonic() + max(1, wait), cancel_event)
        phase = "receipt"
        try:
            with self._turn():
                existing = self._read_receipt()
                digest = hashlib.sha256((self.binding_id() + "\0" + prompt).encode()).hexdigest()
                if existing and existing["job_id"] == job_id:
                    output = existing.get("output")
                    if (existing.get("outcome") == "completed" and existing.get("input_digest") == digest
                            and isinstance(output, str) and output.strip()):
                        return "completed", output
                    return "uncertain", None
                phase = "preflight"
                if not prompt.strip() or "\0" in prompt:
                    return "failed", None
                turn.check()
                if self.target.transport == "droid" and not self.target.droidpod_url:
                    self._require_ime()
                before = self._observe_turn()
                if not before["ready"] or before["code"] != "ready":
                    raise DeviceError(before["code"])
                turn.check()
                # Retain only a claim for older jobs when the latest receipt is replaced.
                claim = self.state_dir / (".sent-" + hashlib.sha256(job_id.encode()).hexdigest())
                try:
                    claim.touch(mode=0o600, exist_ok=False)
                except FileExistsError:
                    return "uncertain", None
                identity = {"job_id": job_id, "input_digest": digest, "started_at": int(time.time())}
                self._write_receipt({**identity, "state": "dispatched"})
                phase = "dispatch"
                self._dispatch_text(prompt, before, turn)
                phase = "reply"
                candidate = self._reply(prompt, before, turn)
                turn.check()
                self._write_receipt({**identity, "state": "finished", "outcome": "completed", "output": candidate})
                return "completed", candidate
        except DeviceError as exc:
            if phase == "reply":
                return "uncertain", None
            if exc.code == "quota_exhausted":
                return "quota_exhausted", None
            if exc.code == "login_required":
                return "login_required", None
            if phase == "preflight" or (phase == "dispatch" and exc.code in (
                    "device_composer_unavailable", "device_app_not_running", "adb_unicode_input_required")):
                return "failed", None
            return "uncertain", None
        except (OSError, UnicodeError):
            return "uncertain", None

    def close(self) -> None:
        return None
