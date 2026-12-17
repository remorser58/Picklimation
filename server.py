"""Local API, device worker and distinct connector listener for Picklimation."""
import argparse
from contextlib import ExitStack, contextmanager
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
from socketserver import TCPServer
import stat
import sys
import threading
import time

import chat
import api_product
import local_mcp
import mcp_wire
import service_proxy
import responses_api
from browser_bridge import BrowserBridge, BrowserError, BrowserTarget
import targets
from browser_queue import BrowserRunner
from device_bridge import DeviceBridge, DeviceError
from device_queue import DeviceRunner
from ledger import (ACCOUNT_NAME, ACTIVE_JOBS, DEFAULT_ACCOUNT, FAILURE_SECONDS, FINAL, MAX_ACCOUNTS, MAX_RUNS,
                    MODELS, RUN_PAGE, OUTPUT_BYTES, PROMPT_BYTES, REPLAY_SECONDS, TTL_SECONDS, VERSION,
                    Ledger, Problem, is_device_transport, require, valid_account)
import omp_profile
import worker
import workspace
from workspace import Workspace

LIMIT = 512 * 1024
KEYS = ("owner",) + MODELS
DEFAULT_HOME = Path.home() / ".picklimation"
ERROR_TYPES = {401: "authentication_error", 403: "permission_error", 429: "rate_limit_error"}

HINTS = {
    "invalid_max_age": "Use max_age=0 for fresh reads or up to 300 seconds on a listed reusable action.",
    "invalid_service_batch": "Supply 1 to 8 service items with their action and fields. Use one account per batch.",
    "unauthorized": "Use owner.key on the owner port and the worker key on the connector port.",
    "invalid_device_binding": "Use the dedicated device binding configured by pickle2api.",
    "device_account_unsupported": "Use a device account listed by GET /v1/accounts or register it first.",
    "invalid_account": "Use a worker account from GET /v1/accounts with 1 to 32 lowercase ID characters.",
    "invalid_accounts": "Use distinct worker accounts including default and a positive local account cap.",
    "unknown_account": "Check the active accounts with GET /v1/accounts on the owner port.",
    "accounts_paused": "Each worker account is held. Inspect GET /v1/accounts before resuming one.",
    "account_dispatch_cap": "This account reached its local five-hour dispatch cap. Wait for the window.",
    "invalid_idempotency_key": "Send Idempotency-Key with 1 to 96 characters from a-z, A-Z, 0-9 and ._:-.",
    "idempotency_conflict": "This key already holds a different request. Use a new key for a new request.",
    "invalid_model_or_role": f"Use model {MODELS[0]} and role worker, reviewer or researcher.",
    "invalid_prompt": f"Send a non-empty prompt of at most {PROMPT_BYTES} UTF-8 bytes.",
    "booking_time_passed": "Choose a future date and time in Korea (UTC+09:00).",
    "invalid_booking_action": "Choose search, availability or prepare. Confirm in the Naver app.",
    "invalid_booking_date": "Use a valid YYYY-MM-DD date in Korea.",
    "invalid_booking_party_size": "Set party_size to an integer from 1 to 100.",
    "invalid_booking_place": "Provide a place or area on one line, up to 120 characters.",
    "invalid_booking_time": "Use HH:MM in 24-hour Korean time. The prepare action requires time.",
    "invalid_booking_url": "Use a canonical booking.naver.com business or item link without tracking parameters.",
    "invalid_checkout": "Send date and a later checkout date in YYYY-MM-DD format.",
    "invalid_service_action": "Choose an action listed by pickle services for the selected service.",
    "invalid_service_name": "Use the name of a service connected in Pickle, up to 64 characters.",
    "invalid_query": "Use a single line of 1 to 500 characters for query.",
    "invalid_origin": "Send the departure point as a single line of up to 500 characters.",
    "invalid_party_size": "Use an integer from 1 to 100 for party_size.",
    "invalid_date": "Use a valid YYYY-MM-DD date.",
    "invalid_time": "Use HH:MM in the 24-hour clock.",
    "missing_service_field": "Check the action's required fields with GET /v1/pickle/services.",
    "unknown_booking_field": "Use only booking fields listed by GET /v1/pickle/booking.",
    "unknown_service_field": "Use only fields listed by GET /v1/pickle/services for this service.",
    "use_availability_for_dates": "Use availability or prepare to filter by date, time and party size.",
    "context_length_exceeded": f"The transcript exceeds {PROMPT_BYTES} UTF-8 bytes. Shorten or summarize it.",
    "still_running": "The job is not finished. Send the same request again to keep waiting for it.",
    "tools_unsupported": "Text only. Remove tools and tool_choice.",
    "text_messages_only": "Send text messages with the role system, developer, user or assistant.",
    "invalid_stream_options": "Send stream_options only with stream=true, as an object with include_usage.",
    "response_format_unsupported": "Text only. Remove response_format or set its type to text.",
    "unsupported_chat_fields": "Send model, messages, stream and the controls that GET /v1/capabilities lists.",
    "queue_full": "Wait for unfinished jobs to end.",
    "job_not_found": "Use the id returned when the job was created.",
    "manual": "Dispatch is paused. Resume it when you are ready.",
    "uncertain": "A delivery could not be confirmed. Check the app for the earlier job, then resume dispatch.",
    "quota_exhausted": "Pickle reported its usage limit. Check the account, then resume dispatch.",
    "login_required": "Sign in to Pickle again, then resume dispatch.",
    "local_dispatch_cap": "The local five-hour dispatch cap is reached. Wait, or restart with a higher cap.",
    "failed": "The worker reported a failure. Nothing is sent again on its own.",
    "cancelled": "The job was cancelled. Nothing is sent again on its own.",
    "expired": "The job passed its deadline before delivery.",
    "workspace_disabled": "Start the server with --workspace to allow file access.",
    "write_denied": "Changing files needs --allow-write on the server.",
    "exec_denied": "Running commands needs --allow-exec on the server.",
    "exec_busy": "Another command is still running on this server. Wait for its result.",
    "exec_limit": f"This job ran {MAX_RUNS} commands, the most that one job may run.",
    "server_stopping": "The server is stopping. Nothing was run.",
    "invalid_after": "The only query on this path is after, a whole number.",
    "stale_or_wrong_ticket": "Call reserve again. A ticket belongs to one job.",
    "pickle_transport_changed": "The server now uses another transport than this request pinned. Submit again.",
    "device_transport_inactive": "Device/browser actions are available only when running in macos, droid, aside or cdp mode.",
    "device_action_forbidden": "Only safe UI navigation actions (open_app, refresh, scroll_up, scroll_down) are permitted.",
    "unknown_device_transport": "Use macos, droid, aside or cdp transport.",
    "unknown_browser_transport": "Use aside or cdp browser transport.",
    "browser_url_refused": "Pass an HTTPS pickle.com URL without credentials or fragments.",
    "aside_profile_refused": "Pass an Aside profile UUID from `aside host profiles`.",
    "aside_missing": "Install Aside Browser CLI (`aside`) or ensure it is on PATH or ~/.local/bin/aside.",
    "aside_unavailable": "Open Aside Browser and ensure `aside mcp --profile <uuid>` is reachable.",
    "aside_protocol_error": "Aside Browser MCP returned an unexpected protocol response.",
    "aside_profile_disconnected": "Open the selected Aside Browser profile window first.",
    "aside_tab_unavailable": "Open Aside Browser and verify the profile ID with `aside host profiles`.",
    "chrome_profile_refused": "Pass a Google Chrome profile folder name such as Default or Profile 1.",
    "invalid_cdp_port": "Pass a Chrome DevTools port between 1 and 65535.",
    "cdp_unavailable": "Start Google Chrome/Chromium with --remote-debugging-port=9222 on 127.0.0.1.",
    "cdp_protocol_error": "The loopback CDP debugger returned an invalid WebSocket/protocol frame.",
    "browser_directory_refused": "Ensure the private browser state directory belongs to you with permissions 0700.",
    "browser_disconnected": "The attached browser tab closed or disconnected. Reopen or restart.",
    "browser_page_changed": "The attached Pickle browser page reloaded unexpectedly during inspection.",
    "browser_timeout": "Timed out communicating with the attached browser session.",
    "browser_navigation_failed": "Failed to navigate the attached browser tab to Pickle.",
    "browser_composer_unavailable": "Use an actual Pickle chat URL with one composer and a Send button. The public download page has no chat.",
    "browser_draft_present": "Save or remove the unsent draft in the selected chat before dispatch.",
    "browser_ambiguous_tab": "Keep just one tab open at the selected chat URL on this debugging port.",
    "browser_receipt_invalid": "Stop the server and reconcile the last browser turn with the saved receipt before resuming.",
    "adb_unicode_input_required": "Select ADB Keyboard (com.android.adbkeyboard/.AdbIME) on the intended device or configure DroidPod.",
    "browser_provider_busy": "Pickle Web is currently generating a reply. Try again shortly.",
    "device_directory_refused": "Ensure the private state folder belongs to you with permissions 0700.",
    "device_app_not_installed": "Install Pickle on the target device or check the macOS app path or iPhone Mirroring.",
    "device_app_not_running": "Open Pickle on the target device first or run open_app.",
    "device_composer_unavailable": "Navigate to a Pickle chat input screen and dismiss any blocking dialog.",
    "device_provider_busy": "Pickle is currently finishing a response. Try again shortly.",
    "device_timeout": "Timed out inspecting or communicating with the local device.",
    "device_starting": "Check /v1/readiness after the first device observation.",
    "browser_starting": "Check /v1/readiness after the first browser observation.",
    "device_unavailable": "Could not reach the local Pickle device bridge.",
    "device_protocol_error": "Received malformed UI payload from the device bridge.",
    "macos_automation_unsupported": "macOS UI automation requires macOS and /usr/bin/osascript.",
    "macos_accessibility_denied": "Enable Accessibility permission for your terminal in System Settings > Privacy & Security.",
    "macos_automation_denied": "Allow System Events automation in System Settings > Privacy & Security.",
    "adb_missing": "Install Android platform-tools (adb) on PATH or configure --droidpod-url.",
    "adb_unavailable": "Ensure USB debugging is enabled and `adb get-state` returns `device`.",
    "invalid_device_serial": "Pass a valid Android ADB serial without special shell characters.",
    "droidpod_not_configured": "Pass both --droidpod-url and a private 0600 --droidpod-key-file.",
    "droidpod_key_invalid": "Use a valid 0600 private key file inside a 0700 directory for DroidPod.",
    "droidpod_unauthorized": "Check the DroidPod Bearer token in --droidpod-key-file.",
    "droidpod_unavailable": "Could not reach the DroidPod Remote MCP server.",
    "action_approval_required": "Pickle is waiting for human confirmation of a payment, order, booking or phone call.",
    "invalid_request": "A field is missing, unknown or of the wrong type.",
    "invalid_messages": "Send messages as a list of 1 to 128 items.",
    "invalid_message_content": "Each message needs non-empty text content without NUL characters.",
    "last_user_message_required": "The last message must have the role user.",
    "invalid_ttl": f"ttl_seconds must be a whole number from {TTL_SECONDS[0]} to {TTL_SECONDS[1]}.",
    "invalid_workspace": "workspace must be none, read, write or exec.",
    "unknown_model": f"Use model {MODELS[0]}.",
    "invalid_wait": "The only query on this path is wait, a whole number from 0 to 25 seconds.",
    "not_found": "No such path on this listener.",
    "post_only": "Use POST on this path.",
    "json_only": "Send Content-Type: application/json.",
    "length_required": "Send a Content-Length header.",
    "oversize": "Send a non-empty body of at most 512 KiB.",
    "truncated_request": "The body was shorter than its Content-Length.",
    "malformed_json": "The body must be one JSON object without duplicate keys or non-finite numbers.",
    "unsupported_encoding": "Send the body with Content-Length, not chunked.",
    "duplicate_header": "A header this request depends on was sent more than once.",
    "browser_origin_forbidden": "Requests from a browser page are refused.",
    "invalid_host": "Address the server as 127.0.0.1 with its port.",
    "unsupported_protocol": "Use an MCP protocol version accepted by initialize.",
    "inactive_transport": "The owner runs this server on its other transport.",
    "unknown_action": "Unknown tool. Read the tool list again.",
    "invalid_arguments": "A tool argument is missing, unknown or invalid.",
    "invalid_ticket": "Send id and ticket returned by reserve.",
    "already_dispatched": "This job was already received.",
    "dispatch_paused": "Dispatch is paused. Resume before work continues.",
    "invalid_outcome": "outcome must be completed, failed, uncertain, quota_exhausted or login_required.",
    "invalid_output": f"A completed report needs non-empty output of at most {OUTPUT_BYTES} UTF-8 bytes.",
    "output_not_allowed": "Send output only with the outcome completed.",
    "stale_or_conflicting_result": "This job already has a different report.",
    "not_received": "This job is reserved but not received.",
    "not_running": "Workspace tools and skill_read work only while the job is running.",
    "workspace_denied": "This job was not granted workspace access.",
    "workspace_paused": "Dispatch is paused.",
    "workspace_unavailable": "The project folder is missing or unavailable.",
    "workspace_changed": "The project folder changed.",
    "workspace_rejected": "The file operation was refused. Check WORKSPACE.md.",
    "skill_not_found": "No such skill or file.",
    "skill_rejected": "The skill file path was refused.",
}
REASONS = {**workspace.REASONS, **omp_profile.REASONS}


def error_body(status, code, detail=None, **extra):
    kind = ERROR_TYPES.get(status, "api_error" if status >= 500 else "invalid_request_error")
    if code in ("workspace_rejected", "skill_rejected") and detail in REASONS:
        detail, extra = REASONS[detail], {"reason": detail, **extra}
    return {"error": {"code": code, "type": kind,
                      "message": detail or HINTS.get(code) or code.replace("_", " "), **extra}}


HINTS.update(responses_api.HINTS)


def failure(job):
    state = job["state"]
    if state not in FINAL:
        return 504, error_body(504, "still_running", job_id=job["id"])
    code = 429 if state == "quota_exhausted" else 409 if state == "cancelled" else 502
    return code, error_body(code, state, job_id=job["id"])


def private(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = home.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise SystemExit("Use an owner-only directory with permissions 0700.")


def create_key(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write(secrets.token_urlsafe(32) + "\n")


def worker_account(label):
    return DEFAULT_ACCOUNT if label == MODELS[0] else label.removeprefix("account.")


def keys(home, create=False, *, include_lead=False):
    named = sorted(p.stem for p in home.glob("account.*.key"))
    if len(named) >= MAX_ACCOUNTS or any(not valid_account(worker_account(n))
                                         or worker_account(n) == DEFAULT_ACCOUNT for n in named):
        raise SystemExit("Invalid worker account key filenames or too many accounts.")
    result = {}
    if named and any(not os.path.lexists(home / (name + ".key")) for name in KEYS):
        raise SystemExit("A pool key is present but a bootstrap key is missing. Restore the original key.")
    for name in (*KEYS, *named, *(("lead",) if include_lead else ())):
        path = home / (name + ".key")
        if ((create and name in KEYS) or name == "lead") and not os.path.lexists(path):
            create_key(path)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, encoding="ascii") as stream:
                st = os.fstat(fd)
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                        or st.st_nlink != 1 or st.st_size > 256):
                    raise SystemExit("Each key must be a private regular file with permissions 0600.")
                key = stream.read(257).strip()
        except FileNotFoundError:
            raise SystemExit("Missing key. Run server.py init for first use, or restore the key.") from None
        except (OSError, UnicodeError):
            raise SystemExit("Cannot read the private key file.") from None
        if not re.fullmatch(r"[a-zA-Z0-9_-]{40,128}", key) or key in result.values():
            raise SystemExit("Invalid or repeated key.")
        result[name] = key
    return result


def account_key(home, account, remove=False):
    if not valid_account(account) or account == DEFAULT_ACCOUNT:
        raise SystemExit("Use a named account: 1 to 32 lowercase ID characters. default uses the bootstrap key.")
    with instance(home):
        auth = keys(home)
        label = "account." + account
        path = home / (label + ".key")
        if not remove and label in auth:
            return path
        if remove and label not in auth:
            raise SystemExit("Unknown worker account.")
        if not remove and len(auth) - 1 >= MAX_ACCOUNTS:
            raise SystemExit(f"At most {MAX_ACCOUNTS} worker accounts, including default.")
        if Ledger(home / "jobs.sqlite3").account_busy(account):
            raise SystemExit("Finish or cancel jobs bound to this account, or restore its original key.")
        if remove:
            path.unlink()
        else:
            create_key(path)
        return path


@contextmanager
def instance(home):
    import fcntl
    try:
        fd = os.open(home / "server.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        raise SystemExit("Cannot open the private server lock. Check server.lock and its owner.") from None
    with os.fdopen(fd, "wb") as lock:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_size:
            raise SystemExit("Use an empty, private server.lock file owned by this account.")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A server already owns this directory.") from None
        # Earlier setup commands created this empty file with the caller's umask.
        if stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        yield


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def invalid_number(_):
    raise ValueError("invalid number")


class ConnectionStatus:
    def __init__(self, clock):
        self._lock = threading.Lock()
        self._clock = clock
        self._workers = {}
        self._replies = {}

    def observe(self, action, result, account=DEFAULT_ACCOUNT):
        with self._lock:
            self._workers[account] = int(self._clock())
            if action == "report" and result.get("state") == "completed" and result.get("replay") is False:
                self._replies[account] = self._workers[account]

    def snapshot(self, transport, *, eligible=None, account=None):
        with self._lock:
            workers = {name: at for name, at in self._workers.items()
                       if (account is None or name == account) and (eligible is None or name in eligible)}
            reply = (max(self._replies.values(), default=None) if account is None
                     else self._replies.get(account))
            result = {"transport": transport, "worker_seen_at": max(workers.values(), default=None),
                      "reply_seen_at": reply}
            if eligible is not None and transport == "connector":
                now = int(self._clock())
                result["ready_accounts"] = sorted(
                    name for name, at in workers.items() if 0 <= now - at <= api_product.WORKER_FRESH_SECONDS)
            return result


def connection_status(store):
    return vars(store).setdefault("_connection_status", ConnectionStatus(store.clock))


class Endpoint(ThreadingHTTPServer):
    request_queue_size = 32
    daemon_threads = True
    keepalive = 15
    held = 8

    def __init__(self, port, store, auth, owner, public_host=None, chat_wait=30, keyless=False, product=False):
        self.store, self.auth, self.owner = store, auth, owner
        self.product = product
        self.activity = connection_status(store)
        self.public_host, self.chat_wait, self.keyless = public_host, chat_wait, keyless
        self.slots = threading.BoundedSemaphore(32 if owner else 12)
        self.holds = threading.BoundedSemaphore(self.held)
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def drain(self, seconds):
        until, taken = time.monotonic() + seconds, 0
        while taken < self.held and self.holds.acquire(timeout=max(0, until - time.monotonic())):
            taken += 1
        for _ in range(taken):
            self.holds.release()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Picklimation/" + VERSION
    sys_version = ""
    timeout = 2
    committed = False
    finished = False

    def log_message(self, *args):
        pass

    def header(self, name, default=""):
        values = self.headers.get_all(name) or []
        require(len(values) <= 1, "duplicate_header")
        return values[0] if values else default

    def authenticate(self):
        require(self.header("Origin", None) is None, "browser_origin_forbidden", 403)
        allowed = {"127.0.0.1:%d" % self.server.server_port, "localhost:%d" % self.server.server_port}
        if not self.server.owner and self.server.public_host:
            allowed.update((self.server.public_host, self.server.public_host + ":443"))
        require(self.header("Host").lower() in allowed, "invalid_host", 403)
        auth = self.header("Authorization")
        require(auth.isascii() and auth.startswith("Bearer "), "unauthorized", 401)
        name = next((n for n, k in self.server.auth.items() if hmac.compare_digest(auth[7:], k)), None)
        require(name is not None and (name in ("owner", "lead")) == self.server.owner, "unauthorized", 401)
        if name == "lead":
            require(self.path == "/mcp", "unauthorized", 403)
        return name

    def read_object(self):
        require("Transfer-Encoding" not in self.headers, "unsupported_encoding")
        if (self.server.owner and self.server.product and
                re.fullmatch(r"/v1/responses/resp_[0-9a-f-]{36}/cancel", self.path)
                and self.header("Content-Length", None) in (None, "0")):
            return {}
        require(self.header("Content-Type").split(";")[0].strip().lower() == "application/json",
                "json_only", 415)
        size = self.header("Content-Length")
        require(re.fullmatch("[0-9]{1,9}", size), "length_required", 411)
        require(0 < int(size) <= LIMIT, "oversize", 413)
        raw = self.rfile.read(int(size))
        require(len(raw) == int(size), "truncated_request")
        try:
            obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                             parse_constant=invalid_number)
            json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
        except (ValueError, UnicodeError, RecursionError):
            raise Problem(400, "malformed_json") from None
        require(isinstance(obj, dict))
        return obj

    def send(self, status, value=None, extra=None):
        sse = isinstance(value, bytes)
        body = (value if sse else (b"" if value is None else
                json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()))
        keep = (not sse and status < 400 and not self.server.store.stop.is_set()
                and self.header("Connection", "").lower() != "close")
        self.close_connection = not keep
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8" if sse else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive" if keep else "close")
        headers = {}
        if status >= 400 or status == 202:
            headers["X-Should-Retry"] = "false"
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        if status == 405:
            headers["Allow"] = "POST"
        headers.update(extra or {})
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.finished = True

    def gone(self):
        sock = self.connection
        wait = sock.gettimeout()
        try:
            sock.settimeout(0)
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return True
        finally:
            sock.settimeout(wait)

    def hold(self, key, job, extra, completion=None, stream_error=None):
        db = self.server.store
        completion = completion or chat.completion
        stream_error = stream_error or chat.stream_error
        self.api_stream_error = stream_error
        if not self.server.holds.acquire(blocking=False):
            return False
        try:
            self.send_response(200)
            for name, value in {"Content-Type": "text/event-stream; charset=utf-8",
                                "Cache-Control": "no-store", "Connection": "close",
                                "X-Accel-Buffering": "no", **extra}.items():
                self.send_header(name, value)
            self.committed = True
            self.end_headers()
            while job["state"] not in FINAL and not db.stop.is_set():
                self.wfile.write(b": waiting\n")
                job = db.get(job["id"], self.server.keepalive)
            done = job["state"] == "completed"
            tell = key is not None and not done and job["state"] in FINAL and not self.gone()
            self.wfile.write(completion(job, True) if done else stream_error(failure(job)[1]))
            self.finished = True
            if tell:
                db.told(key)
        finally:
            self.server.holds.release()
        return True

    def fail(self, status, body):
        if self.finished:
            raise
        if not self.committed:
            return self.send(status, body)
        try:
            self.wfile.write(getattr(self, "api_stream_error", chat.stream_error)(body))
        except OSError:
            pass

    def _device_bridge(self, account):
        db = self.server.store
        bridges = getattr(db, "device_bridges", {})
        require(bool(bridges), "device_transport_inactive", 409)
        bridge = bridges.get(account or DEFAULT_ACCOUNT)
        require(bridge is not None, "unknown_account", 404)
        return bridge

    def mcp_headers(self, data):
        version = self.header("MCP-Protocol-Version", None)
        method, params = data.get("method"), data.get("params", {})
        if version == mcp_wire.CURRENT or mcp_wire.modern(method, params):
            meta = mcp_wire.metadata(params)
            if (not version or version != meta.get(mcp_wire.PROTOCOL)
                    or self.header("Mcp-Method") != method
                    or (method == "tools/call" and self.header("Mcp-Name") != (params.get("name") if isinstance(params, dict) else None))):
                return mcp_wire.error(data.get("id"), -32020, "MCP headers disagree with request")
        else:
            require(version is None or version in worker.VERSIONS, "unsupported_protocol")
        return None

    def route_worker(self, label, data):
        db, model, account = self.server.store, MODELS[0], worker_account(label)
        require(db.routes[model] == "connector", "inactive_transport", 403)
        require(account in db.worker_accounts(model), "unauthorized", 401)
        require(self.command == "POST", "post_only", 405)

        def observe(action, result):
            self.server.activity.observe(action, result, account)

        if self.path == "/mcp":
            problem = self.mcp_headers(data)
            if problem:
                return self.send(400, problem)
            result = worker.rpc(db, model, data, account=account, observe=observe, explain=error_body)
            return self.send(202 if result is None else 200, result)
        m = re.fullmatch(r"/work/(reserve|receive|report|skill_read|workspace_[a-z]{1,16})", self.path)
        require(m, "not_found", 404)
        result = worker.invoke(db, model, m.group(1), data, account=account)
        observe(m.group(1), result)
        return self.send(200, result)

    def route_owner(self, data):
        db, path = self.server.store, self.path
        if path == "/mcp":
            import client
            require(self.command == "POST", "post_only", 405)
            problem = self.mcp_headers(data)
            if problem:
                return self.send(400, problem)
            result = client.MCP(lead=True, db=db).handle(data)
            return self.send(202 if result is None else 200, result)
        proxy = path.startswith(service_proxy.ROOT + "/")
        if self.command == "POST" and (proxy or path in ("/v1/jobs", "/v1/chat/completions", "/v1/responses")):
            expected = self.header("X-Pickle-Transport", None)
            require(expected is None or expected == db.routes[MODELS[0]],
                    "pickle_transport_changed", 409)
        if proxy:
            return service_proxy.route(self, data)
        if self.server.product or (self.command == "GET" and path in ("/v1/readiness", "/v1/health")):
            data = api_product.normalize(data)
            if api_product.route(self, data, failure=failure, error_body=error_body):
                return
        if self.command == "GET":
            if path == "/v1/models":
                return self.send(200, {"object": "list", "data": [
                    {"id": m, "object": "model", "created": 0, "owned_by": "local"} for m in MODELS]})
            if path == "/v1/capabilities":
                return self.send(200, {"object": MODELS[0] + ".capabilities", "version": VERSION,
                    "idempotency": {"header": "Idempotency-Key", "required": True,
                                    "unknown_outcome": "not_resent"},
                    "limits": {"prompt_bytes": PROMPT_BYTES, "output_bytes": OUTPUT_BYTES,
                               "ttl_seconds": list(TTL_SECONDS), "active_jobs": ACTIVE_JOBS,
                               "request_bytes": LIMIT},
                    "chat_controls_ignored": list(chat.IGNORED),
                    **({"api_product": api_product.capabilities(db)} if self.server.product else {}),
                    "keyless_chat": {"enabled": self.server.keyless, "replay_seconds": REPLAY_SECONDS,
                                     "failure_seconds": FAILURE_SECONDS,
                                     "same_request": "joins_or_replays",
                                     "stream": "held_sse_with_comments",
                                     "unfinished": "504_still_running"},
                    "transport": db.routes, "chat": "text_only",
                    "worker_accounts": list(db.worker_accounts(MODELS[0])),
                    "connection": self.server.activity.snapshot(db.routes[MODELS[0]]),
                    "stream": "buffered_sse", "tools": False, "usage": False,
                    "chat_wait_seconds": self.server.chat_wait, "fallback": False,
                    "workspace": worker.workspace_mode(db) if not is_device_transport(db.routes[MODELS[0]]) else "none",
                    "omp_profile": db.profile.summary() if db.profile else None,
                    "exec": {"enabled": not is_device_transport(db.routes[MODELS[0]]) and worker.workspace_mode(db) == "exec",
                             "confinement": "sandbox-exec",
                             "project_writes": db.exec_writes_project(MODELS[0]),
                             "network": "+".join(kind for kind, on in (
                                 ("internet", db.workspace and db.workspace.network),
                                 ("local_sockets", db.workspace and db.workspace.sockets)) if on) or "none",
                             "timeout_seconds": list(workspace.EXEC_SECONDS), "runs_per_job": MAX_RUNS,
                             "runs_page": RUN_PAGE,
                             "output_bytes": workspace.OUTPUT_HEAD + workspace.OUTPUT_TAIL,
                             "record": "command_and_end_without_output"},
                    "quota_route": "provider_account_only",
                    "billing_verification": "unavailable"})
            if path == "/v1/accounts":
                return self.send(200, db.accounts_view())
            if path == "/v1/quota":
                return self.send(200, db.quota())
            m = re.fullmatch(r"/v1/device/(status|observe)(?:\?account=([^&]+))?", path)
            if m:
                account = m.group(2)
                require(account is None or valid_account(account), "unknown_account", 404)
                bridge = self._device_bridge(account)
                try:
                    return self.send(200, bridge.status() if m.group(1) == "status" else bridge.observe())
                except (DeviceError, BrowserError) as exc:
                    raise Problem(503 if exc.code.endswith("unavailable") else 409, exc.code) from None
            m = re.fullmatch(r"/v1/jobs/([0-9a-f-]{36})/runs(?:\?(.*))?", path)
            if m:
                after = re.fullmatch("after=([0-9]{1,18})", m.group(2) or "after=0")
                require(after, "invalid_after")
                return self.send(200, db.runs(m.group(1), int(after.group(1))))
            m = re.fullmatch(r"/v1/jobs/([0-9a-f-]{36})(?:\?(.*))?", path)
            require(m, "not_found", 404)
            wait = re.fullmatch("wait=([0-9]{1,9})", m.group(2) or "wait=0")
            require(wait and int(wait.group(1)) <= 25, "invalid_wait")
            return self.send(200, db.get(m.group(1), int(wait.group(1))))
        if path == "/v1/device/control":
            action = data.get("action")
            account = data.get("account")
            require(action in local_mcp.DEVICE_ACTIONS, "device_action_forbidden", 403)
            require(account is None or valid_account(account), "unknown_account", 404)
            bridge = self._device_bridge(account)
            try:
                return self.send(200, bridge.control(action))
            except (DeviceError, BrowserError) as exc:
                raise Problem(503 if exc.code.endswith("unavailable") else 409, exc.code) from None
        m = re.fullmatch(r"/v1/workspace/(workspace_[a-z]{1,16})", path)
        if m:
            action = m.group(1)
            require(action in {t["name"] for t in workspace.TOOLS}, "unknown_action", 404)
            return self.send(200, db.owner_workspace(action, data))
        if path == "/v1/jobs":
            job, fresh = db.submit(self.header("Idempotency-Key"), data)
            return self.send(201 if fresh else 200, job)
        if path == "/v1/chat/completions":
            normalized, stream = chat.parse(data)
            if self.server.product:
                account = self.header("X-Worker-Account", None)
                if account is not None:
                    normalized["account"] = account
            key = self.header("Idempotency-Key", None)
            keyless = key is None and self.server.keyless
            if keyless:
                normalized = chat.canonical(normalized)
                key = db.auto_key(normalized)
            job, _ = db.submit(key or "", normalized)
            headers = {"X-Job-Id": job["id"], "Location": "/v1/jobs/" + job["id"]}
            if stream and job["state"] not in FINAL and self.hold(key if keyless else None, job, headers):
                return
            job = db.get(job["id"], self.server.chat_wait)
            if job["state"] == "completed":
                return self.send(200, chat.completion(job, stream), headers)
            if not self.server.product and not keyless and not stream and job["state"] not in FINAL:
                return self.send(202, job, headers)
            code, body = failure(job)
            if code == 504:
                headers.update({"X-Should-Retry": "true", "Retry-After": "1"})
            tell = keyless and code != 504 and not self.gone()
            self.send(code, body, headers)
            if tell:
                db.told(key)
            return
        m = re.fullmatch(r"/v1/jobs/([0-9a-f-]{36})/cancel", path)
        if m:
            require(data == {})
            return self.send(200, db.cancel(m.group(1)))
        m = re.fullmatch(rf"/v1/accounts/({ACCOUNT_NAME})/(pause|resume)", path)
        if m:
            require(data == {})
            return self.send(200, db.account_control(m.group(1), m.group(2) == "pause"))
        m = re.fullmatch(r"/v1/quota/(picklimation)/(pause|resume)", path)
        require(m, "not_found", 404)
        require(data == {})
        return self.send(200, db.control(m.group(1), m.group(2) == "pause"))

    def dispatch(self):
        self.committed = False
        self.finished = False
        self.api_stream_error = None
        try:
            user = self.authenticate()
            data = self.read_object() if self.command == "POST" else None
            if self.server.owner:
                return self.route_owner(data)
            return self.route_worker(user, data)
        except Problem as exc:
            return self.fail(exc.status, error_body(exc.status, exc.code, exc.detail, **exc.extra))
        except OSError:
            return
        except Exception:
            return self.fail(500, error_body(500, "device_unavailable", "Check stored state."))

    do_POST = do_GET = dispatch


def run(args, home):
    with instance(home), ExitStack() as stack:
        auth = keys(home, include_lead=True)
        worker_keys = {label: key for label, key in auth.items() if label not in ("owner", "lead")}
        accounts = tuple(worker_account(label) for label in worker_keys)
        bridges = {}
        device_binding = None
        device_transport = getattr(args, "device_transport", None)
        if device_transport:
            if accounts != (DEFAULT_ACCOUNT,):
                raise SystemExit("Keep named connector keys in a separate --home from device mode.")
            saved = api_product.read_config(home)
            saved["backend"] = device_transport
            targets.select_default(saved, args)
            device_binding = {}
            try:
                for target in targets.resolve(saved):
                    bridge = (BrowserBridge(target, home) if isinstance(target, BrowserTarget)
                              else DeviceBridge(target, home))
                    stack.callback(bridge.close)
                    device_binding[target.account] = bridge.binding_id()
                    bridges[target.account] = bridge
            except (BrowserError, DeviceError) as exc:
                raise SystemExit(HINTS.get(exc.code, exc.code)) from None
        profile = None
        if getattr(args, "omp_profile", False):
            try:
                profile = omp_profile.load(str(home))
            except omp_profile.ProfileError as exc:
                raise SystemExit(str(exc)) from None
            if args.workspace and omp_profile.overlaps(args.workspace, profile.roots):
                raise SystemExit("Keep the skill folders apart from the project folder.")
        ws = None
        if args.workspace:
            try:
                ws = Workspace(args.workspace, allow_write=args.allow_write, allow_exec=args.allow_exec,
                               sockets=args.exec_sockets, network=args.exec_network,
                               readable=[*args.exec_read, *(profile.folders() if profile else ())],
                               links=profile.links(str(Path.home().resolve())) if profile else None,
                               protect=[str(home.resolve()), *args.exec_deny])
            except ValueError as exc:
                raise SystemExit(workspace.REASONS.get(str(exc), str(exc))) from None
            stack.callback(ws.close)
        db = Ledger(home / "jobs.sqlite3", workspace=ws, profile=profile,
                    accounts=accounts, account_cap=getattr(args, "account_cap", None),
                    device_binding=device_binding, caps={MODELS[0]: args.pickle_cap})
        db.device_bridges = bridges
        db.recover_device()
        if getattr(args, "require_idle", False):
            with db.tx(read_only=True) as conn:
                if conn.execute("SELECT 1 FROM jobs WHERE state IN "
                                "('queued','offered','running') LIMIT 1").fetchone():
                    raise SystemExit("미완료 작업이 있어 자동 시작하지 않습니다.")
        owner = stack.enter_context(Endpoint(args.port, db, {n: auth[n] for n in ("owner", "lead")}, True,
                                             chat_wait=args.chat_wait,
                                             keyless=getattr(args, "keyless_chat", False),
                                             product=getattr(args, "api_product", False)))
        connector = stack.enter_context(Endpoint(args.worker_port, db, worker_keys,
                                                  False, args.public_host))
        if bridges:
            db.device_runners = {
                name: (BrowserRunner(db, bridge, owner.activity, name)
                       if isinstance(bridge, BrowserBridge)
                       else DeviceRunner(db, bridge, owner.activity, name))
                for name, bridge in bridges.items()
            }
            for runner in db.device_runners.values():
                stack.callback(runner.close)
                runner.start()
        for srv in (owner, connector):
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            stack.callback(srv.shutdown)
        stack.callback(lambda: (db.halt(), owner.drain(1)))
        if profile:
            info = profile.summary()
            print(f"OMP profile {info['preset']} {info['sha256'][:12]}, {info['skills']} skills", flush=True)
        print(f"Owner 127.0.0.1:{owner.server_port}    Connector 127.0.0.1:{connector.server_port}",
              flush=True)
        signal.pause()


def profile_command(args, home):
    try:
        if args.action == "build":
            if not args.model:
                raise SystemExit("Name the OMP model whose preset to use with --model.")
            kit = os.path.realpath(os.path.expanduser(args.superkit))
            shipped = [os.path.join(kit, "skills")] if os.path.isdir(os.path.join(kit, "skills")) else []
            extra = [p for p in args.skills if os.path.realpath(os.path.expanduser(p)) not in shipped]
            built, skipped, missing = omp_profile.build(str(home), kit, args.model, shipped + extra)
            for folder, why in skipped:
                print("skipped", folder + ":", why, file=sys.stderr)
            for rule in missing:
                print(f"warning: {rule} could not be read", file=sys.stderr)
            print(json.dumps({**built.summary(), "roots": built.roots}, ensure_ascii=False))
            return
        loaded = omp_profile.load(str(home))
        print(loaded.text if args.action == "text" else
              json.dumps({**loaded.summary(), "roots": loaded.roots}, ensure_ascii=False))
    except omp_profile.ProfileError as exc:
        raise SystemExit(str(exc)) from None


def main():
    os.umask(0o077)
    if os.name != "posix":
        raise SystemExit("Requires macOS or Linux.")
    parser = argparse.ArgumentParser()
    cmds = parser.add_subparsers(dest="command", required=True)
    cmds.add_parser("init", help="Create two local keys and the job ledger once.")
    cmds.add_parser("account-add", help="Provision a private connector key while stopped.").add_argument("account")
    cmds.add_parser("account-remove", help="Remove an idle named account's key while stopped.").add_argument("account")
    profile = cmds.add_parser("omp-profile", help="Build or read the OMP operating profile.")
    profile.add_argument("action", choices=("build", "show", "text"))
    profile.add_argument("--model")
    profile.add_argument("--superkit", default=str(Path.home() / ".omp" / "omp-ulw"))
    profile.add_argument("--skills", action="append", default=[], metavar="FOLDER")
    serve = cmds.add_parser("serve", help="Run both local listeners in the foreground.")
    serve.add_argument("--api-product", action="store_true")
    serve.add_argument("--device-transport", choices=("macos", "droid", "aside", "cdp"))
    serve.add_argument("--app-path")
    serve.add_argument("--adb-serial")
    serve.add_argument("--droidpod-url")
    serve.add_argument("--droidpod-key-file")
    serve.add_argument("--aside-profile")
    serve.add_argument("--chrome-profile")
    serve.add_argument("--cdp-port", type=int)
    serve.add_argument("--browser-url")
    serve.add_argument("--require-idle", action="store_true")
    serve.add_argument("--port", type=int, default=int(os.getenv("PICKLIMATION_PORT", "8085")))
    serve.add_argument("--worker-port", type=int, default=8086)
    serve.add_argument("--workspace")
    serve.add_argument("--allow-write", action="store_true")
    serve.add_argument("--allow-exec", action="store_true")
    serve.add_argument("--exec-sockets", action="store_true")
    serve.add_argument("--exec-read", action="append", default=[], metavar="FOLDER")
    serve.add_argument("--exec-deny", action="append", default=[], metavar="FOLDER")
    serve.add_argument("--exec-network", action="store_true")
    serve.add_argument("--omp-profile", action="store_true")
    serve.add_argument("--public-host", type=str.lower)
    serve.add_argument("--chat-wait", type=int, default=30)
    serve.add_argument("--keyless-chat", action="store_true")
    serve.add_argument("--account-cap", type=int)
    serve.add_argument("--pickle-cap", type=int)
    args = parser.parse_args()
    home = Path(os.getenv("PICKLIMATION_HOME") or DEFAULT_HOME).expanduser()
    if args.command == "serve":
        targets.check_worker_host(args.public_host, args.device_transport)
    private(home)
    if args.command == "init":
        with instance(home):
            path = home / "jobs.sqlite3"
            first = not path.exists() and not any(home.glob("*.key"))
            Ledger(path, create=first)
            keys(home, True)
        print("Private keys and job ledger ready in", home)
        return
    if args.command in ("account-add", "account-remove"):
        remove = args.command == "account-remove"
        path = account_key(home, args.account, remove)
        print("Removed worker key" if remove else "Private worker key file", path)
        return
    if args.command == "omp-profile":
        return profile_command(args, home)
    if (not 0 <= args.chat_wait <= 600 or any(c is not None and c < 1 for c in
            (args.pickle_cap, args.account_cap)) or args.port == args.worker_port or
            any(p < 1 or p > 65535 for p in (args.port, args.worker_port))):
        parser.error("Check the port, wait or dispatch cap.")
    if args.allow_write and not args.workspace:
        parser.error("--allow-write requires --workspace.")
    if args.allow_exec and not args.allow_write:
        parser.error("--allow-exec requires --allow-write.")
    if (args.exec_sockets or args.exec_network or args.exec_read or args.exec_deny) and not args.allow_exec:
        parser.error("--exec-sockets, --exec-network, --exec-read and --exec-deny require --allow-exec.")
    if args.workspace:
        root = Path(args.workspace)
        if not root.is_absolute() or not root.is_dir() or root.is_symlink():
            parser.error("Choose an existing absolute project directory without a symlink.")
        if os.path.realpath(root) != os.path.normpath(root):
            parser.error("Pass the resolved path without symlinked folders: " + os.path.realpath(root))
        forbidden = (home.resolve(), Path(__file__).resolve().parent)
        if any(root.resolve() == p or root.resolve() in p.parents or p in root.resolve().parents
               for p in forbidden):
            parser.error("Keep the project separate from the server source and its private storage.")
    if args.public_host and not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]", args.public_host):
        parser.error("Pass the exact DNS name, without a scheme or port.")

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    try:
        run(args, home)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
