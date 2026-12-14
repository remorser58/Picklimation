"""Optional Pickle2api entry points, interactive discovery/setup and local discovery surface."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import errno
import fcntl
import http.client
import json
import os
from pathlib import Path
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time

from ledger import DEFAULT_ACCOUNT, MAX_ACCOUNTS, MODELS, VERSION, is_device_transport, require, valid_account

MODEL = MODELS[0]
PRODUCT = "Pickle2api"
ALIAS = PRODUCT.lower()
DEFAULT_PORT = 8085
CONFIG_NAME = "api-product.json"
REPO_URL = "https://github.com/remorser58/Picklimation"

SIGNED_IN = ("ready", "device_provider_busy", "browser_provider_busy", "action_approval_required")

SESSION_HELP = {
    "aside_missing": "Aside CLI를 찾을 수 없습니다. Aside를 설치하거나 PATH 또는 ~/.local/bin/aside를 확인하세요.",
    "aside_unavailable": "Aside에 연결할 수 없습니다. Aside 앱을 실행한 뒤 다시 시작하세요.",
    "aside_profile_disconnected": "Aside에서 선택한 프로필 창을 연 뒤 다시 시작하세요.",
    "aside_tab_unavailable": "Aside 프로필 ID를 aside host profiles로 확인한 뒤 다시 시작하세요.",
    "cdp_unavailable": "Chrome/Chromium을 --remote-debugging-port=9222로 실행한 뒤 다시 시작하세요.",
    "chrome_profile_refused": "Default 또는 Profile N 형식의 Chrome 프로필 디렉터리를 지정하세요.",
    "action_approval_required": "결제·예약·구독 해지·전화 승인 프롬프트는 직접 확인한 뒤 진행하세요.",
}


def normalize(data):
    """Aliases change the advertised name, never the destination or old request bytes."""
    if isinstance(data, dict) and isinstance(data.get("model"), str):
        if data["model"].casefold() in (ALIAS, "pickle", "pickle2api", "picklimation"):
            return {**data, "model": MODEL}
    return data


def browser_session(db):
    runners = getattr(db, "device_runners", {})
    if any(getattr(runner.bridge, "attached", None) for runner in runners.values()):
        return "existing_profile"
    return None


def capabilities(db):
    route = db.routes[MODEL]
    device = is_device_transport(route)
    kind = route.partition(":")[0] if device else route
    return {
        "name": PRODUCT,
        "model_aliases": [ALIAS, MODEL],
        "endpoints": ["/v1/chat/completions", "/v1/responses", "/v1/models",
                      "/v1/readiness", "/v1/health", "/v1/device/status",
                      "/v1/device/observe", "/v1/device/control", "/v1/workspace"],
        "backend": kind,
        "device_binding": route.partition(":")[2] if device else None,
        "browser_session": browser_session(db) if kind in ("aside", "cdp") else None,
        "device_accounts": list(db.worker_accounts(MODEL)) if device else None,
        "account_header": "X-Worker-Account",
        "conversation_isolation": (
            "attached_browser_session" if kind in ("aside", "cdp")
            else "device_app_session" if device
            else "connector_managed"
        ),
        "response_content": "text",
        "stream": "durably_completed_answer_in_sse",
        "native_tool_calls": False,
        "token_usage": None,
        "fallback": False,
        "local_mcp": True,
        "responses": {"input": "text_or_transcript", "background": True,
                      "retrieve": True, "cancel": "background_only",
                      "previous_response_id": False, "store_false": False},
    }


def readiness(db):
    route = db.routes[MODEL]
    quota, accounts = db.dispatch_status(MODEL)
    eligible = {name for name, account in accounts.items() if not account["paused"]}
    observation = getattr(db, "_connection_status", None)
    seen = observation.snapshot(route, eligible=eligible) if observation else {}
    reply_seen = seen.get("reply_seen_at")
    if is_device_transport(route):
        kind = route.partition(":")[0]
        profiles = {}
        runners = getattr(db, "device_runners", {})
        for name, runner in runners.items():
            status = runner.status()
            hold = quota["paused"] or accounts[name]["paused"]
            if hold:
                status.update(ready=False, code=hold)
            profiles[name] = status
        candidates = [s for name, s in profiles.items() if name in eligible]
        state = next((s for s in candidates if s["ready"]),
                     candidates[0] if candidates else profiles.get(DEFAULT_ACCOUNT, {
                         "ready": False, "code": "device_starting", "provider": MODEL, "transport": kind
                     })).copy()
        reply_seen = max((s["reply_seen_at"] for s in profiles.values() if s.get("reply_seen_at") is not None),
                         default=reply_seen)
        state["device_accounts"] = profiles
    else:
        ready = seen.get("worker_seen_at") is not None
        state = {"ready": ready, "code": "ready" if ready else "connector_requires_worker",
                 "provider": MODEL, "transport": route}
    result = {"object": ALIAS + ".readiness", **state,
              "provider_live_verified": reply_seen is not None, "reply_seen_at": reply_seen}
    if quota["paused"]:
        result.update(ready=False, code=quota["paused"])
    result["active_jobs"] = quota["active"]
    result["version"] = VERSION
    return result


def route(handler, data, *, failure, error_body):
    """Called on the authenticated owner listener."""
    path, method = handler.path, handler.command
    if method == "GET" and path == "/v1/models":
        handler.send(200, {"object": "list", "data": [
            {"id": name, "object": "model", "created": 0, "owned_by": "local"}
            for name in (ALIAS, MODEL)]})
        return True
    if method == "GET" and path.startswith("/v1/models/"):
        name = path.removeprefix("/v1/models/")
        require(name in (ALIAS, MODEL), "unknown_model", 404)
        handler.send(200, {"id": name, "object": "model", "created": 0, "owned_by": "local"})
        return True
    if method == "GET" and path == "/v1/health":
        handler.send(200, {"object": ALIAS + ".health", "status": "running",
                          "version": VERSION, "provider": MODEL})
        return True
    if method == "GET" and path == "/v1/readiness":
        result = readiness(handler.server.store)
        handler.send(200 if result["ready"] else 503, result)
        return True
    if path == "/v1/responses" or path.startswith("/v1/responses/"):
        import responses_api
        return responses_api.route(handler, data, failure=failure, error_body=error_body)
    return False


def discover_adb_devices():
    """Return connected ADB devices as [(serial, description)]. Empty when adb is absent."""
    from device_bridge import DEVICE_SERIAL, adb_path
    adb = adb_path()
    if not adb:
        return []
    try:
        res = subprocess.run([adb, "devices", "-l"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        if res.returncode != 0:
            return []
        rows = []
        for line in res.stdout.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device" and DEVICE_SERIAL.fullmatch(parts[0]):
                rows.append((parts[0], " ".join(parts[2:])[:60] or parts[0]))
        return rows
    except (OSError, subprocess.SubprocessError):
        return []


def discover_macos_app(custom_path=None):
    """Return discovered macOS Pickle.app path if installed, else None."""
    from device_bridge import DEFAULT_MACOS_APP, macos_app_exists
    if sys.platform != "darwin":
        return None
    candidates = [custom_path] if custom_path else []
    candidates += [DEFAULT_MACOS_APP, str(Path.home() / "Applications" / "Pickle.app")]
    for candidate in candidates:
        if candidate and macos_app_exists(candidate):
            return candidate
    return None


def aside_listing():
    """Aside Browser profiles on this computer as [(profile_id, label, connected)]."""
    from browser_bridge import ASIDE_PROFILE, aside_command
    command = aside_command()
    if not command:
        return []
    try:
        answer = subprocess.run([command, "host", "profiles", "--json"], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=20)
        rows = json.loads(answer.stdout).get("profiles", []) if answer.returncode == 0 else []
        return [
            (row["profileId"], str(row.get("label") or row["profileId"][:8])[:60], row.get("connected") is True)
            for row in rows if isinstance(row, dict) and isinstance(row.get("profileId"), str)
            and ASIDE_PROFILE.fullmatch(row["profileId"])
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return []


def chrome_listing():
    """Google Chrome profiles on macOS as [(directory, label, scripted)]."""
    from browser_bridge import CHROME_PROFILE, chrome_root, chrome_tools
    if not chrome_tools():
        return []
    root, rows = chrome_root(), []
    try:
        known = json.loads((root / "Local State").read_text(encoding="utf-8"))["profile"]["info_cache"]
        for directory in sorted(known, key=lambda name: (name != "Default", len(name), name)):
            if not CHROME_PROFILE.fullmatch(directory) or not isinstance(known[directory], dict):
                continue
            try:
                settings = json.loads((root / directory / "Preferences").read_text(encoding="utf-8"))
                scripted = settings.get("browser", {}).get("allow_javascript_apple_events") is True
            except (OSError, ValueError, KeyError, TypeError):
                scripted = False
            rows.append((directory, str(known[directory].get("name") or directory)[:60], scripted))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    return rows


def cdp_listing(ports=(9222, 9223)):
    """Discover local loopback CDP endpoints on standard debugging ports as [(port, summary)]."""
    found = []
    for port in ports:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.6)
        try:
            conn.request("GET", "/json/version", headers={"Host": f"127.0.0.1:{port}"})
            res = conn.getresponse()
            if res.status == 200:
                info = json.loads(res.read(16384).decode("utf-8"))
                found.append((port, str(info.get("Browser") or "Chromium")[:60]))
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            pass
        finally:
            conn.close()
    return found


def session_profiles(config):
    """Return {account: (kind, profile)} for configured aside/chrome browser accounts."""
    from browser_bridge import ASIDE_PROFILE, CHROME_PROFILE
    names = {DEFAULT_ACCOUNT, *config.get("browser_accounts", {})}
    sessions = {}
    for kind, pattern in (("aside", ASIDE_PROFILE), ("chrome", CHROME_PROFILE)):
        chosen = config.get(kind + "_profiles", {})
        if (not isinstance(chosen, dict) or not set(chosen) <= names or set(chosen) & set(sessions)
                or not all(isinstance(v, str) and pattern.fullmatch(v) for v in chosen.values())
                or len(set(chosen.values())) != len(chosen)):
            raise SystemExit("Invalid signed-in browser profiles configuration.")
        sessions.update({name: (kind, profile) for name, profile in chosen.items()})
    return sessions


def session_states(sessions, cdp_port=9222):
    """Probe each Aside/CDP session safely without sending a message."""
    from browser_bridge import BrowserBridge, BrowserError, BrowserTarget

    def look(session):
        kind, profile = session
        with tempfile.TemporaryDirectory(prefix="pickle-session-") as scratch:
            try:
                target = (
                    BrowserTarget(transport="aside", aside_profile=profile)
                    if kind == "aside"
                    else BrowserTarget(transport="cdp", chrome_profile=profile, cdp_port=cdp_port)
                )
                with BrowserBridge(target, Path(scratch).resolve()) as bridge:
                    return bridge.status()["code"]
            except BrowserError as exc:
                return exc.code

    if not sessions:
        return {}
    with ThreadPoolExecutor(max_workers=min(4, len(sessions))) as pool:
        return dict(zip(sessions, pool.map(look, sessions)))


def choose_session(account, attached):
    """Interactive selector for Aside Browser or Chrome CDP profiles."""
    taken = {session for name, session in attached.items() if name != account}
    listing = [row for row in (
        *((("aside", profile), label, usable) for profile, label, usable in aside_listing()),
        *((("cdp", profile), label, usable) for profile, label, usable in chrome_listing()),
    ) if row[0] not in taken]
    if not listing:
        return attached.get(account)
    print("이미 로그인된 브라우저 프로필을 찾습니다.", flush=True)
    states = session_states([session for session, _, usable in listing if usable])
    signed, others = [], []
    for session, label, usable in listing:
        kind, profile = session
        browser = "Aside" if kind == "aside" else "Chrome CDP"
        shown = label if label == profile[:8] else f"{label} · {profile[:8] if kind == 'aside' else profile}"
        code = states.get(session, "aside_profile_disconnected" if kind == "aside" else ("ready" if usable else "cdp_unavailable"))
        if code in SIGNED_IN:
            signed.append((session, f"이미 로그인된 {browser} 프로필 사용 · {shown}"))
        else:
            others.append((session, f"{browser} 프로필 사용 · {shown} · {code}"))
    options = [*signed, (None, "프로필 지정 없이 진행"), *others]
    return choose(f"[{account}] {PRODUCT} 웹 연결 선택", options)


def read_config(home):
    path = home / CONFIG_NAME
    if not path.exists():
        return {}
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_nlink != 1:
        raise SystemExit("The 2api settings must be a private regular file (0600).")
    if st.st_size > 8192:
        raise SystemExit("Invalid 2api settings size.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit("Cannot read 2api settings. Restore the original settings file.") from None
    allowed_fields = {
        "schema", "provider", "backend", "port", "worker_port", "chat_wait", "dispatch_cap", "account_cap",
        "app_path", "adb_serial", "droidpod_url", "droidpod_key_file", "device_accounts",
        "url", "cdp_port", "browser_accounts", "aside_profiles", "chrome_profiles",
        "workspace", "allow_write", "allow_exec",
    }
    if (not isinstance(value, dict) or value.get("schema") != 1 or value.get("provider") != MODEL
            or set(value) - allowed_fields
            or value.get("backend") not in ("macos", "droid", "aside", "cdp", "connector")):
        raise SystemExit("The settings belong to another provider or use an unsupported backend.")
    validate_options(value)
    session_profiles(value)
    return value


def validate_options(config):
    for name in ("port", "worker_port"):
        if name in config and (type(config[name]) is not int or not 1 <= config[name] <= 65535):
            raise SystemExit("Invalid API port: " + name)
    if config.get("port", DEFAULT_PORT) == config.get("worker_port", DEFAULT_PORT + 1):
        raise SystemExit("Owner and connector ports must differ.")
    if "chat_wait" in config and (type(config["chat_wait"]) is not int or not 0 <= config["chat_wait"] <= 600):
        raise SystemExit("chat_wait must be a whole number from 0 to 600.")
    if config.get("cdp_port") is not None and (type(config["cdp_port"]) is not int or not 1 <= config["cdp_port"] <= 65535):
        raise SystemExit("Invalid CDP port.")
    for name in ("dispatch_cap", "account_cap"):
        if config.get(name) is not None and (type(config[name]) is not int or config[name] < 1):
            raise SystemExit(name + " must be a positive whole number.")
    for group in ("device_accounts", "browser_accounts"):
        if group in config:
            accounts = config[group]
            if (not isinstance(accounts, dict) or len(accounts) >= MAX_ACCOUNTS or DEFAULT_ACCOUNT in accounts
                    or not all(valid_account(k) and isinstance(v, (dict, str)) for k, v in accounts.items())):
                raise SystemExit(f"Invalid {group} configuration.")


def write_config(home, value):
    encoded = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if len(encoded.encode("utf-8")) > 8192:
        raise SystemExit("Invalid 2api settings size.")
    fd, filename = tempfile.mkstemp(prefix=".api-product-", dir=home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(encoded)
            out.flush()
            os.fsync(out.fileno())
        os.replace(filename, home / CONFIG_NAME)
        directory = os.open(home, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(filename):
            os.unlink(filename)


def initialize(home):
    import server
    server.private(home)
    with server.instance(home):
        path = home / "jobs.sqlite3"
        first = (not path.exists() and not any(home.glob("*.key"))
                 and not (home / CONFIG_NAME).exists() and not (home / "device").exists()
                 and not (home / "browser").exists())
        if not first:
            server.keys(home)
        server.Ledger(path, create=first)
        server.keys(home, first)


def connection_info(home, config):
    print(f"{PRODUCT} {VERSION} · {config['backend']}")
    print(f"Base URL  http://127.0.0.1:{config['port']}/v1")
    print(f"모델      {ALIAS}")
    print(f"키 파일   {home / 'owner.key'} (내용은 표시하지 않습니다)")
    if config.get("workspace"):
        print(f"작업 폴더  {config['workspace']}")
    if config["backend"] in ("aside", "cdp"):
        attached = session_profiles(config)
        print("웹 URL    " + str(config.get("url") or "https://www.pickle.com/"))
        if attached:
            print("브라우저   " + ", ".join(f"{k}={v[0]}:{v[1][:12]}" for k, v in attached.items()))
    print(f"계정 관리  python3 {ALIAS}.py manage --home {shlex.quote(str(home))}", flush=True)


def nudge_star_once(first_setup):
    if not first_setup:
        return False
    print(f"★ 도움이 되셨다면 GitHub Star로 응원해 주세요  {REPO_URL}", flush=True)
    return True


def choose(title, options):
    print("\n" + title)
    for index, (_, label) in enumerate(options, 1):
        print(f"  {index}  {label}")
    while True:
        answer = input("선택 [Enter 1 / q 종료] ").strip().lower() or "1"
        if answer == "q":
            raise SystemExit(0)
        if answer.isascii() and answer.isdigit() and len(answer) <= 2 and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1][0]
        print(f"1부터 {len(options)} 사이의 번호를 입력하세요.")


def select_ports(config):
    """Inspect both TCP ports together without touching external services."""
    with socket.socket() as owner, socket.socket() as worker:
        for key, sock in (("port", owner), ("worker_port", worker)):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            port = config[key]
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise SystemExit(f"포트 {port}을 열 수 없습니다. {exc.strerror}") from None
                sock.bind(("127.0.0.1", 0))
                free = sock.getsockname()[1]
                if choose(f"포트 {port} 사용 중", [(True, f"빈 포트 {free}로 변경하고 저장"), (False, "종료")]):
                    config[key] = free
                else:
                    raise SystemExit(0)


def start_menu(current, config, args):
    """Interactive onboarding helper for choosing backend & session interactively."""
    if not current and not args.backend:
        app_found = discover_macos_app(args.app_path)
        adb_found = discover_adb_devices()
        aside_found = aside_listing()
        cdp_found = cdp_listing()
        opts = []
        if app_found:
            opts.append(("macos", f"macOS Pickle 앱 직접 제어 ({app_found})"))
        elif sys.platform == "darwin":
            opts.append(("macos", "macOS Pickle 앱 직접 제어 (Accessibility)"))
        if aside_found:
            opts.append(("aside", f"Aside 브라우저 세션 연결 ({len(aside_found)}개 프로필 감지)"))
        opts.append(("cdp", f"Chrome CDP 웹 세션 연결 ({len(cdp_found)}개 디버깅 포트 감지)" if cdp_found else "Chrome CDP 웹 세션 연결 (--remote-debugging-port)"))
        opts.append(("droid", f"Android Pickle 앱 제어 ({len(adb_found)}대 ADB 기기 감지)" if adb_found else "Android Pickle 앱 제어 (ADB / DroidPod)"))
        opts.append(("connector", "원격 커넥터 / MCP 워커 모드"))
        config["backend"] = choose(PRODUCT + " · 연결 방식 선택", opts)
    if config["backend"] == "aside":
        attached = session_profiles(config)
        if not config.get("aside_profiles", {}).get(DEFAULT_ACCOUNT):
            chosen = choose_session(DEFAULT_ACCOUNT, attached)
            if chosen and chosen[0] == "aside":
                config["aside_profiles"] = {**config.get("aside_profiles", {}), DEFAULT_ACCOUNT: chosen[1]}
    elif config["backend"] == "cdp" and not config.get("cdp_port"):
        cdps = cdp_listing()
        if cdps:
            config["cdp_port"] = choose("Chrome CDP 포트 선택", [(p, f"127.0.0.1:{p} · {b}") for p, b in cdps])
    elif config["backend"] == "droid" and not config.get("adb_serial") and not config.get("droidpod_url"):
        adbs = discover_adb_devices()
        if len(adbs) == 1:
            config["adb_serial"] = adbs[0][0]
        elif len(adbs) > 1:
            config["adb_serial"] = choose("ADB 기기 선택", [(s, f"{s} · {d}") for s, d in adbs])


def read_status(home):
    import client
    try:
        port, key = client.owner_config()
    except client.ClientError:
        raise SystemExit(f"소유자 키를 읽을 수 없습니다. python3 {ALIAS}.py doctor --home {shlex.quote(str(home))}로 확인하세요.") from None
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/v1/readiness", headers={"Authorization": "Bearer " + key})
        answer = conn.getresponse()
        raw = answer.read(65537)
        if len(raw) > 65536 or answer.getheader("Content-Type", "").split(";")[0] != "application/json":
            raise SystemExit("Invalid status response.")
        body = json.loads(raw)
        if not isinstance(body, dict) or body.get("object") != ALIAS + ".readiness":
            raise SystemExit(f"포트 {port}에서 {PRODUCT}를 확인할 수 없습니다.")
        return answer.status, body
    except (OSError, http.client.HTTPException, ValueError):
        raise SystemExit(f"포트 {port}에 연결할 수 없습니다.") from None
    finally:
        conn.close()


def diagnose(home, config):
    from browser_bridge import aside_command, validate_cdp_port
    from device_bridge import adb_path, macos_app_exists, osascript_path, validate_droidpod_url
    connection_info(home, config)
    issues = []
    if not (home / CONFIG_NAME).is_file():
        issues.append("아직 저장된 설정이 없습니다.")
    backend = config.get("backend")
    if backend == "macos":
        if sys.platform != "darwin" or not osascript_path():
            issues.append("macOS 손쉬운 사용(osascript) 환경이 필요합니다.")
        elif not macos_app_exists(config.get("app_path")):
            issues.append("Pickle.app을 찾을 수 없습니다. https://www.pickle.com/download/mac 에서 설치하거나 --app-path로 지정하세요.")
    elif backend == "droid":
        if config.get("droidpod_url"):
            if not validate_droidpod_url(config["droidpod_url"]) or not config.get("droidpod_key_file"):
                issues.append("DroidPod URL과 private 0600 키 파일(--droidpod-key-file)을 확인하세요.")
        elif not adb_path():
            issues.append("adb가 없거나 DroidPod 설정이 필요합니다.")
    elif backend == "aside":
        if not aside_command():
            issues.append(SESSION_HELP["aside_missing"])
        else:
            profiles = config.get("aside_profiles") or {}
            if not profiles.get(DEFAULT_ACCOUNT):
                issues.append("--aside-profile <UUID>를 지정하세요 (`aside host profiles --json`).")
            else:
                listing = {pid: conn for pid, _, conn in aside_listing()}
                for acc, pid in profiles.items():
                    if not listing.get(pid):
                        issues.append(f"[{acc}] {SESSION_HELP['aside_profile_disconnected']}")
    elif backend == "cdp":
        port = config.get("cdp_port") or 9222
        if not validate_cdp_port(port):
            issues.append("올바른 --cdp-port (1..65535)를 지정하세요.")
        elif not cdp_listing((port,)):
            issues.append(f"127.0.0.1:{port} CDP 엔드포인트에 연결할 수 없습니다 ({SESSION_HELP['cdp_unavailable']}).")
    if (home / CONFIG_NAME).is_file():
        import server
        try:
            server.keys(home)
        except SystemExit as exc:
            issues.append(str(exc))
        if not (home / "jobs.sqlite3").is_file():
            issues.append("작업 원장이 없습니다.")
    if issues:
        for issue in issues:
            print("- " + issue)
        raise SystemExit(1)
    print("저장된 설정과 실행 환경을 확인했습니다. 실시간 연결은 status로 확인하세요.")


def manage_accounts(home, config):
    import client
    try:
        caps = client.status()
        if caps.get("api_product", {}).get("name") != PRODUCT:
            raise SystemExit("지정한 포트에서 실행 중인 2API 제품을 확인하세요.")
        connection_info(home, config)
        while True:
            _, status = read_status(home)
            table = client.request("GET", "/v1/accounts")
            options = [(None, "새로고침")]
            for row in table["data"]:
                paused = row["paused"]
                used = str(row["dispatches_5h"]) + "/" + str(row["cap_5h"] or "∞")
                code = paused or table["paused"] or status["code"]
                action = "상한 확인" if paused == "account_dispatch_cap" else "재개" if paused else "일시정지"
                options.append((row, f"{row['account']}  {code}  5시간 {used}건  · {action}"))
            selected = choose("연결 상태  " + (table["paused"] or status["code"]), options)
            if selected is None:
                continue
            name = selected["account"]
            if selected["paused"] == "account_dispatch_cap":
                continue
            action = "resume" if selected["paused"] else "pause"
            if choose(name, [(False, "돌아가기"), (True, f"{action} 실행")]):
                client.account_control(name, action)
    except client.ClientError as exc:
        raise SystemExit(f"{PRODUCT} 연결 확인 실패. {exc}") from None


def run_server(argv):
    import server
    original = sys.argv
    try:
        sys.argv = ["server.py", *argv]
        server.main()
    finally:
        sys.argv = original


def main(argv=None):
    try:
        return run(argv)
    except (EOFError, KeyboardInterrupt):
        print("\n종료했습니다.")
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise SystemExit(f"포트가 사용 중입니다. python3 {ALIAS}.py start로 다른 포트를 선택하세요.") from None
        raise SystemExit(f"{PRODUCT} 실행 실패. {exc.strerror or exc}") from None


def run(argv=None):
    import server
    from browser_bridge import ASIDE_PROFILE, CHROME_PROFILE, DEFAULT_CDP_PORT, validate_cdp_port
    argsv = list(sys.argv[1:] if argv is None else argv)
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    parser = argparse.ArgumentParser(
        prog=ALIAS, description=PRODUCT + " · 피클 로컬 API 및 MCP 게이트웨이",
        epilog="start  연결하고 실행  |  doctor  설치 점검  |  status  서버 상태  |  mcp  로컬 MCP 서버")
    commands = ("start", "doctor", "manage", "setup", "serve", "status", "account-add", "account-remove", "mcp")
    parser.add_argument("command", nargs="?", choices=commands, default="start" if interactive and not argsv else "serve")
    parser.add_argument("--home", type=Path, help="Private state directory.")
    parser.add_argument("--backend", choices=("macos", "droid", "aside", "cdp", "connector"))
    parser.add_argument("--app-path", help="macOS Pickle.app path (default /Applications/Pickle.app).")
    parser.add_argument("--adb-serial", help="Android ADB device serial for --backend droid.")
    parser.add_argument("--droidpod-url", help="DroidPod Remote MCP URL for --backend droid.")
    parser.add_argument("--droidpod-key-file", help="Private 0600 key file for DroidPod MCP.")
    parser.add_argument("--aside-profile", help="Aside Browser profile UUID for --backend aside.")
    parser.add_argument("--chrome-profile", help="Chrome profile directory (Default, Profile 1, ...) for --backend cdp.")
    parser.add_argument("--cdp-port", type=int, help="Loopback Chrome DevTools port for --backend cdp (default 9222).")
    parser.add_argument("--url", help="Target https://www.pickle.com/ URL for browser modes.")
    parser.add_argument("--workspace", help="Absolute project folder for local MCP manipulation or connector workers.")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--allow-exec", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--worker-port", type=int)
    parser.add_argument("--chat-wait", type=int)
    parser.add_argument("--dispatch-cap", type=int)
    parser.add_argument("--account-cap", type=int)
    parser.add_argument("--account", help="Worker/device/browser account alias.")
    args = parser.parse_args(argsv)
    if args.command == "mcp":
        import client
        if args.home:
            os.environ[MODEL.upper() + "_HOME"] = str(args.home.expanduser().absolute())
        if args.port:
            os.environ[MODEL.upper() + "_PORT"] = str(args.port)
        client.serve(sys.stdin.buffer, sys.stdout.buffer)
        return
    if os.name != "posix":
        parser.error("Picklimation supports macOS and Linux.")
    if args.aside_profile is not None and not ASIDE_PROFILE.fullmatch(args.aside_profile):
        parser.error("Pass a valid Aside UUID to --aside-profile.")
    if args.chrome_profile is not None and not CHROME_PROFILE.fullmatch(args.chrome_profile):
        parser.error("Pass Default or Profile N to --chrome-profile.")
    if args.cdp_port is not None and not validate_cdp_port(args.cdp_port):
        parser.error("Pass a valid loopback port (1..65535) to --cdp-port.")
    home = (args.home or Path(os.getenv(MODEL.upper() + "_HOME") or server.DEFAULT_HOME)).expanduser().absolute()
    os.environ[MODEL.upper() + "_HOME"] = str(home)
    if args.command in ("account-add", "account-remove"):
        if not args.account or not valid_account(args.account):
            parser.error("Pass --account with a valid lowercase alias.")
        if current := read_config(home):
            backend = current.get("backend")
            if backend in ("macos", "droid", "aside", "cdp") and args.account != DEFAULT_ACCOUNT:
                with server.instance(home):
                    if args.command == "account-add":
                        if backend in ("aside", "cdp"):
                            named = dict(current.get("browser_accounts", {}))
                            named[args.account] = {"url": args.url or current.get("url") or "https://www.pickle.com/"}
                            current["browser_accounts"] = named
                            if args.aside_profile:
                                current["aside_profiles"] = {**current.get("aside_profiles", {}), args.account: args.aside_profile}
                            if args.chrome_profile:
                                current["chrome_profiles"] = {**current.get("chrome_profiles", {}), args.account: args.chrome_profile}
                        else:
                            named = dict(current.get("device_accounts", {}))
                            named[args.account] = {
                                k: v for k, v in (
                                    ("app_path", args.app_path),
                                    ("adb_serial", args.adb_serial),
                                    ("droidpod_url", args.droidpod_url),
                                    ("droidpod_key_file", args.droidpod_key_file),
                                ) if v is not None
                            }
                            current["device_accounts"] = named
                    else:
                        if server.Ledger(home / "jobs.sqlite3").device_busy():
                            parser.error("Finish or cancel pending device work before changing pool.")
                        for grp in ("device_accounts", "browser_accounts", "aside_profiles", "chrome_profiles"):
                            if grp in current and isinstance(current[grp], dict):
                                current[grp].pop(args.account, None)
                                if not current[grp]:
                                    current.pop(grp, None)
                    write_config(home, current)
                print(f"Updated {backend} pool account: {args.account}")
                return
        return run_server([args.command, args.account])
    current = read_config(home)
    for key, fallback in (("port", DEFAULT_PORT), ("worker_port", DEFAULT_PORT + 1),
                          ("chat_wait", 60), ("dispatch_cap", None), ("account_cap", None)):
        if getattr(args, key) is None:
            setattr(args, key, current.get(key, fallback))
    os.environ[MODEL.upper() + "_PORT"] = str(args.port)
    if args.command == "status":
        status, body = read_status(home)
        print(json.dumps(body, ensure_ascii=False, indent=2))
        if status != 200:
            raise SystemExit(1)
        return
    guided = args.command == "start"
    if guided and not interactive:
        parser.error("start는 대화형 터미널에서 실행하세요. 자동 실행에는 setup과 serve를 사용하세요.")
    default_backend = current.get("backend") or ("macos" if sys.platform == "darwin" else "connector")
    config = {
        **current,
        "schema": 1,
        "provider": MODEL,
        "backend": args.backend or default_backend,
        "port": args.port,
        "worker_port": args.worker_port,
        "chat_wait": args.chat_wait,
        "dispatch_cap": args.dispatch_cap,
    }
    if args.account_cap is not None:
        config["account_cap"] = args.account_cap
    for key in ("app_path", "adb_serial", "droidpod_url", "droidpod_key_file", "url", "cdp_port", "workspace"):
        value = getattr(args, key)
        if value is not None:
            config[key] = value
    if args.aside_profile is not None:
        config["aside_profiles"] = {**config.get("aside_profiles", {}), DEFAULT_ACCOUNT: args.aside_profile}
    if args.chrome_profile is not None:
        config["chrome_profiles"] = {**config.get("chrome_profiles", {}), DEFAULT_ACCOUNT: args.chrome_profile}
    if args.allow_write:
        config["allow_write"] = True
    if args.allow_exec:
        config["allow_exec"] = True
    validate_options(config)
    session_profiles(config)
    if args.command == "doctor":
        return diagnose(home, config)
    if args.command == "manage":
        if not interactive:
            parser.error("manage는 대화형 터미널에서 실행하세요.")
        return manage_accounts(home, config)
    if guided:
        start_menu(current, config, args)
    if args.command == "setup" or guided:
        initialize(home)
        with server.instance(home):
            if read_config(home) != current:
                parser.error("Settings changed before saving setup.")
            if guided:
                select_ports(config)
            if current != config:
                write_config(home, config)
        connection_info(home, config)
        nudge_star_once(not current)
        if not guided:
            return
    elif not current:
        initialize(home)
    values = ["serve", "--api-product", "--keyless-chat",
              "--port", str(config["port"]), "--worker-port", str(config["worker_port"]),
              "--chat-wait", str(config["chat_wait"])]
    if config.get("dispatch_cap") is not None:
        values += ["--pickle-cap", str(config["dispatch_cap"])]
    if config.get("account_cap") is not None:
        values += ["--account-cap", str(config["account_cap"])]
    if config.get("workspace"):
        values += ["--workspace", config["workspace"]]
        if config.get("allow_write"):
            values.append("--allow-write")
        if config.get("allow_exec"):
            values.append("--allow-exec")
    if config["backend"] in ("macos", "droid", "aside", "cdp"):
        values += ["--device-transport", config["backend"]]
        for flag, key in (
            ("--app-path", "app_path"),
            ("--adb-serial", "adb_serial"),
            ("--droidpod-url", "droidpod_url"),
            ("--droidpod-key-file", "droidpod_key_file"),
            ("--browser-url", "url"),
        ):
            if config.get(key):
                values += [flag, str(config[key])]
        if config.get("cdp_port") is not None:
            values += ["--cdp-port", str(config["cdp_port"])]
        if (config.get("aside_profiles") or {}).get(DEFAULT_ACCOUNT):
            values += ["--aside-profile", config["aside_profiles"][DEFAULT_ACCOUNT]]
        if (config.get("chrome_profiles") or {}).get(DEFAULT_ACCOUNT):
            values += ["--chrome-profile", config["chrome_profiles"][DEFAULT_ACCOUNT]]
    run_server(values)
