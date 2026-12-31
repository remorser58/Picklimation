"""Optional Pickle2api entry points, interactive discovery/setup and local discovery surface."""
import argparse
import errno
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

import host_os
import state_files
import targets
from browser_bridge import DEFAULT_CDP_PORT
from ledger import DEFAULT_ACCOUNT, MAX_ACCOUNTS, MODELS, VERSION, is_device_transport, require, valid_account

MODEL = MODELS[0]
PRODUCT = "Pickle2api"
ALIAS = PRODUCT.lower()
DEFAULT_PORT = 8085
CONFIG_NAME = "api-product.json"
REPO_URL = "https://github.com/remorser58/Picklimation"

WORKER_FRESH_SECONDS = 60  # Allow two full 25-second reserve waits and scheduling time.

SESSION_HELP = {
    "browser_composer_unavailable": "현재 페이지에 채팅 입력창과 전송 버튼이 없습니다. 앱 소개 페이지 대신 대화 URL을 지정하거나 기기 연결을 사용하세요.",
    "browser_draft_present": "선택한 채팅의 작성 중인 내용을 저장하거나 지운 뒤 다시 확인하세요.",
    "connector_requires_worker": "작업자를 연결하거나 다른 터미널에서 pickle2api relay를 실행하세요. 이후 status로 다시 확인하세요.",
    "adb_unicode_input_required": "대상 기기에서 ADB Keyboard를 선택하거나 DroidPod를 사용하세요.",
    "aside_missing": "Aside CLI를 찾을 수 없습니다. Aside 설치와 PATH를 확인하세요.",
    "aside_unavailable": "Aside에 연결할 수 없습니다. Aside 앱을 실행한 뒤 다시 시작하세요.",
    "aside_profile_disconnected": "Aside에서 선택한 프로필 창을 연 뒤 다시 시작하세요.",
    "aside_tab_unavailable": "Aside 프로필 ID를 aside host profiles로 확인한 뒤 다시 시작하세요.",
    "cdp_unavailable": "Chrome/Chromium의 --remote-debugging-port와 설정한 --cdp-port가 같은지 확인하세요.",
    "chrome_profile_refused": "Default 또는 Profile N 형식의 Chrome 프로필 디렉터리를 지정하세요.",
    "action_approval_required": "결제·예약·연락·공유 등은 피클에서 직접 확인하세요. 자동 승인하지 않습니다.",
    "login_required": "피클에서 로그인하고 초기 설정을 마치세요.",
    "quota_exhausted": "피클의 일일 한도 안내를 확인하고 사용 가능해지면 직접 재개하세요.",
    "device_composer_unavailable": "피클과의 대화 화면을 열고 입력 중인 글이나 팝업이 있는지 확인하세요.",
    "device_app_not_installed": "선택한 기기의 피클 설치와 앱 경로를 확인하세요.",
    "device_app_not_running": "기기에서 피클 앱을 열고 채팅 화면을 맨 앞으로 가져오세요.",
}


def normalize(data):
    """Aliases change the advertised name, never the destination or old request bytes."""
    if isinstance(data, dict) and isinstance(data.get("model"), str):
        if data["model"].casefold() in (ALIAS, "pickle", MODEL):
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
                      "/v1/device/observe", "/v1/device/control", "/v1/workspace",
                      "/v1/pickle/services", "/v1/pickle/booking", "/v1/pickle/batch", "/mcp"],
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


def readiness(db, *, account=None):
    route = db.routes[MODEL]
    quota, accounts = db.dispatch_status(MODEL)
    if account is not None:
        accounts = {account: accounts[account]}
    paused = quota["paused"] or (accounts[account]["paused"] if account is not None else None)
    eligible = {name for name, info in accounts.items() if not info["paused"]}
    observation = getattr(db, "_connection_status", None)
    seen = observation.snapshot(route, eligible=eligible, account=account) if observation else {}
    reply_seen = seen.get("reply_seen_at")
    if is_device_transport(route):
        kind = route.partition(":")[0]
        profiles = {}
        runners = getattr(db, "device_runners", {})
        for name, runner in runners.items():
            if name not in accounts:
                continue
            status = runner.status()
            hold = quota["paused"] or accounts[name]["paused"]
            if hold:
                status.update(ready=False, code=hold)
            profiles[name] = status
        candidates = [s for name, s in profiles.items() if name in eligible]
        state = next((s for s in candidates if s["ready"]),
                     candidates[0] if candidates else profiles.get(account or DEFAULT_ACCOUNT, {
                         "ready": False, "code": "device_starting", "provider": MODEL, "transport": kind
                     })).copy()
        reply_seen = max((s["reply_seen_at"] for s in profiles.values() if s.get("reply_seen_at") is not None),
                         default=reply_seen)
        state["device_accounts"] = profiles
    else:
        live = [] if paused else seen.get("ready_accounts", [])
        state = {"ready": bool(live), "code": "ready" if live else "connector_requires_worker",
                 "provider": MODEL, "transport": route, "ready_accounts": live}
    result = {"object": ALIAS + ".readiness", **state,
              "provider_live_verified": reply_seen is not None, "reply_seen_at": reply_seen}
    if paused:
        result.update(ready=False, code=paused)
    if not result["ready"]:
        import server
        code = result["code"]
        result["hint"] = SESSION_HELP.get(code) or server.HINTS.get(code, "계정과 연결 상태를 확인하세요.")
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
        res = subprocess.run([adb, "devices", "-l"], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=5)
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
    candidates = [custom_path] if custom_path else [
        DEFAULT_MACOS_APP, str(Path.home() / "Applications" / "Pickle.app")]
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
                                capture_output=True, encoding="utf-8", timeout=20)
        rows = json.loads(answer.stdout).get("profiles", []) if answer.returncode == 0 else []
        return [
            (row["profileId"], str(row.get("label") or row["profileId"][:8])[:60], row.get("connected") is True)
            for row in rows if isinstance(row, dict) and isinstance(row.get("profileId"), str)
            and ASIDE_PROFILE.fullmatch(row["profileId"])
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return []


def cdp_listing(ports=(DEFAULT_CDP_PORT, DEFAULT_CDP_PORT + 1)):
    """Discover local loopback CDP endpoints on standard debugging ports as [(port, summary)]."""
    found = []
    for port in ports:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.6)
        try:
            conn.request("GET", "/json/version", headers={"Host": f"127.0.0.1:{port}"})
            res = conn.getresponse()
            if res.status == 200:
                info = json.loads(res.read(16384).decode("utf-8"))
                if isinstance(info, dict) and isinstance(info.get("Browser"), str) and info["Browser"]:
                    found.append((port, info["Browser"][:60]))
        except (OSError, http.client.HTTPException, ValueError):
            continue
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
        if (not isinstance(chosen, dict) or not set(chosen) <= names
                or not all(isinstance(v, str) and pattern.fullmatch(v) for v in chosen.values())):
            raise SystemExit("Invalid signed-in browser profiles configuration.")
        if config.get("backend") == ("aside" if kind == "aside" else "cdp"):
            sessions.update({name: (kind, profile) for name, profile in chosen.items()})
    return sessions


def choose_session(config: dict) -> str:
    """List connected profiles without opening tabs in unselected accounts."""
    taken = set(config.get("aside_profiles", {}).values())
    options = [(profile, f"{label} · {profile[:8]}") for profile, label, connected in aside_listing()
               if connected and profile not in taken]
    if not options:
        raise SystemExit(SESSION_HELP["aside_profile_disconnected"])
    return choose("연결할 Aside 프로필 선택", options)


def read_config(home):
    path = home / CONFIG_NAME
    if not os.path.lexists(home):
        return {}
    try:
        state_files.directory(home)
        data, _ = host_os.read_private(path, 8192)
        value = json.loads(data.decode("utf-8"))
    except FileNotFoundError:
        return {}
    except host_os.NotPrivate as exc:
        raise SystemExit(str(exc)) from None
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


def listener_ports(args, config):
    """Keep foreground servers and bootstrap clients on the same configured ports."""
    if args.port is None:
        args.port = config.get("port", DEFAULT_PORT)
    if args.worker_port is None:
        args.worker_port = config.get("worker_port", DEFAULT_PORT + 1)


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
    for flag in ("allow_write", "allow_exec"):
        if flag in config and type(config[flag]) is not bool:
            raise SystemExit("Invalid workspace permission: " + flag)
    if "workspace" in config and not isinstance(config["workspace"], str):
        raise SystemExit("Pass an absolute workspace path.")
    for group in ("device_accounts", "browser_accounts"):
        if group in config:
            accounts = config[group]
            if (not isinstance(accounts, dict) or len(accounts) >= MAX_ACCOUNTS or DEFAULT_ACCOUNT in accounts
                    or not all(valid_account(k) and isinstance(v, (dict, str)) for k, v in accounts.items())):
                raise SystemExit(f"Invalid {group} configuration.")


def write_config(home, value):
    validate_options(value)
    session_profiles(value)
    targets.resolve(value)
    encoded = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if len(encoded.encode("utf-8")) > 8192:
        raise SystemExit("Invalid 2api settings size.")
    state_files.publish(home / CONFIG_NAME, encoded.encode("utf-8"))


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
    if config["backend"] == "connector":
        print("MCP 작업자 연결 또는 수동 전달  " + host_os.command(ALIAS + ".py", "relay", "--home", str(home)))
    if config["backend"] == "macos":
        from device_bridge import MIRRORING_APP
        if config.get("app_path") == MIRRORING_APP:
            print("iPhone 미러링에서 피클 대화 화면을 앞으로 가져오세요. 접근성 정보가 부족하면 전달을 중단합니다.")
    if config["backend"] == "droid" and not config.get("droidpod_url"):
        print("한국어와 여러 줄을 입력하려면 대상 기기에서 ADB Keyboard를 선택하세요.")
    if config["backend"] in ("aside", "cdp"):
        attached = session_profiles(config)
        print("웹 연결은 실험 기능입니다. 공개 홈페이지에는 채팅 입력창이 없습니다.")
        print("대화 주소는 --url로 지정하고 실행 후 status에서 준비 상태를 확인하세요.")
        if config["backend"] == "cdp":
            print("CDP는 디버깅 포트로 연결합니다. 프로필 이름은 계정 확인을 보장하지 않습니다.")
        if attached:
            print("브라우저   " + ", ".join(f"{k}={v[0]}:{v[1][:12]}" for k, v in attached.items()))
    print("계정 관리  " + host_os.command(ALIAS + ".py", "manage", "--home", str(home)), flush=True)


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
            host_os.exclusive_port(sock)
            port = config[key]
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                if exc.errno not in (errno.EADDRINUSE, errno.EACCES):
                    raise SystemExit(f"포트 {port}을 열 수 없습니다. {exc.strerror}") from None
                sock.bind(("127.0.0.1", 0))
                free = sock.getsockname()[1]
                if choose(f"포트 {port} 사용 중", [(True, f"빈 포트 {free}로 변경하고 저장"), (False, "종료")]):
                    config[key] = free
                else:
                    raise SystemExit(0)


def start_menu(current, config, args):
    """Interactive onboarding helper for choosing backend & session interactively."""
    if not current and not args.backend and not any((args.aside_profile, args.chrome_profile,
                                                     args.cdp_port, args.adb_serial, args.droidpod_url, args.app_path)):
        app = discover_macos_app()
        devices = discover_adb_devices()
        opts = []
        if app:
            opts.append(("macos", f"Pickle 앱 직접 제어 ({app})"))
        if devices:
            opts.append(("droid", f"Android 피클 사용 (연결된 기기 {len(devices)}대)"))
        opts.append(("connector", "커넥터 / MCP 작업자 또는 수동 전달 (relay)"))
        if not devices:
            opts.append(("droid", "Android 기기 연결 방법 확인"))
        if sys.platform == "darwin" and not app:
            opts.append(("macos", "Pickle 앱 설치 경로 확인"))
        from device_bridge import MIRRORING_APP
        if sys.platform == "darwin" and Path(MIRRORING_APP).is_dir():
            opts.append(("mirroring", "iPhone 미러링에서 피클 연결 (실험 기능)"))
        if args.url:
            opts.extend([("aside", "대화 URL로 Aside 연결 (실험 기능)"),
                         ("cdp", "대화 URL로 Chrome CDP 연결 (실험 기능)")])
        config["backend"] = choose(PRODUCT + " · 연결 방식 선택", opts)
        if config["backend"] == "mirroring":
            config.update(backend="macos", app_path=MIRRORING_APP)
    if config["backend"] == "macos":
        path = discover_macos_app(config.get("app_path"))
        if not path:
            raise SystemExit("Pickle.app을 찾지 못했습니다. --app-path로 설치 경로를 지정하세요.")
        config["app_path"] = path
    elif config["backend"] == "aside" and not config.get("aside_profiles", {}).get(DEFAULT_ACCOUNT):
        config["aside_profiles"] = {**config.get("aside_profiles", {}), DEFAULT_ACCOUNT: choose_session(config)}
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
        command = host_os.command(ALIAS + ".py", "doctor", "--home", str(home))
        raise SystemExit(f"소유자 키를 읽을 수 없습니다. {command}로 확인하세요.") from None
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
    from browser_bridge import aside_command
    from device_bridge import adb_path, macos_app_exists, osascript_path
    connection_info(home, config)
    issues = []
    if not (home / CONFIG_NAME).is_file():
        issues.append("아직 저장된 설정이 없습니다.")
    devices = targets.resolve(config)
    backend = config["backend"]
    if backend == "macos":
        if sys.platform != "darwin" or not osascript_path():
            issues.append("macOS 손쉬운 사용(osascript) 환경이 필요합니다.")
        for target in devices:
            if not macos_app_exists(target.app_path):
                issues.append(f"[{target.account}] 앱을 찾을 수 없습니다. --app-path로 설치 경로를 지정하세요.")
    elif backend == "droid":
        serials = {serial for serial, _ in discover_adb_devices()} if any(d.adb_serial for d in devices) else set()
        for target in devices:
            if target.droidpod_url:
                from device_bridge import DeviceError, _read_secret
                try:
                    _read_secret(target.droidpod_key_file)
                except DeviceError:
                    issues.append(f"[{target.account}] DroidPod 키 파일 경로와 권한을 확인하세요.")
            elif not adb_path() or target.adb_serial not in serials:
                issues.append(f"[{target.account}] adb devices에서 선택한 기기의 연결과 USB 디버깅 승인을 확인하세요.")
            else:
                from device_bridge import DeviceBridge, DeviceError
                try:
                    DeviceBridge(target, home).check_installation()
                except DeviceError as exc:
                    import server
                    issues.append(f"[{target.account}] " + (SESSION_HELP.get(exc.code) or server.HINTS[exc.code]))
    elif backend == "aside":
        if not aside_command():
            issues.append(SESSION_HELP["aside_missing"])
        else:
            connected = {pid for pid, _, online in aside_listing() if online}
            for target in devices:
                if target.aside_profile not in connected:
                    issues.append(f"[{target.account}] {SESSION_HELP['aside_profile_disconnected']}")
    elif backend == "cdp":
        for target in devices:
            if not cdp_listing((target.cdp_port,)):
                issues.append(f"[{target.account}] 127.0.0.1:{target.cdp_port} CDP 연결을 확인하세요.")
    if (home / CONFIG_NAME).is_file():
        import server
        try:
            server.keys(home)
        except SystemExit as exc:
            issues.append(str(exc))
        try:
            host_os.check_private(home / "jobs.sqlite3")
        except (host_os.NotPrivate, OSError):
            issues.append("작업 원장과 접근 권한을 확인하세요.")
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
            route_hold = table.get("route_paused")
            if route_hold:
                options.append(("route", f"전체 전송 경로  {route_hold}  · 보류 해제"))
            for row in table["data"]:
                paused = row["paused"]
                used = str(row["dispatches_5h"]) + "/" + str(row["cap_5h"] or "∞")
                state = status.get("device_accounts", {}).get(row["account"], status)
                code = paused or table["paused"] or state["code"]
                action = "상한 확인" if paused == "account_dispatch_cap" else "재개" if paused else "일시정지"
                if paused == route_hold == "uncertain":
                    print(f"{row['account']}  {code}  5시간 {used}건  · 전체 경로 재개 후 계정 보류를 다시 확인하세요.")
                    continue
                options.append((row, f"{row['account']}  {code}  5시간 {used}건  · {action}"))
            selected = choose("연결 상태  " + (table["paused"] or status["code"]), options)
            if selected is None:
                continue
            if selected == "route":
                if choose("앱에서 이전 작업의 처리 여부를 확인하세요. 재개하면 대기 중인 작업이 전송될 수 있습니다.",
                          [(False, "돌아가기"), (True, "전체 경로 재개 · 계정별 보류 유지")]):
                    client.route_control("resume")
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
    host_os.utf8_streams()
    try:
        return run(argv)
    except (EOFError, KeyboardInterrupt):
        print("\n종료했습니다.")
    except host_os.NotPrivate as exc:
        raise SystemExit(str(exc)) from None
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            command = host_os.command(ALIAS + ".py", "start")
            raise SystemExit(f"포트가 사용 중입니다. {command}로 다른 포트를 선택하세요.") from None
        raise SystemExit(f"{PRODUCT} 실행 실패. {exc.strerror or exc}") from None


def run(argv=None):
    import server
    from browser_bridge import ASIDE_PROFILE, CHROME_PROFILE, validate_cdp_port
    argsv = list(sys.argv[1:] if argv is None else argv)
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    parser = argparse.ArgumentParser(
        prog=ALIAS, description=PRODUCT + " · 피클 로컬 API 및 MCP 게이트웨이",
        epilog="start  연결하고 실행  |  doctor  설치 점검  |  inspect  전송 없이 기기 확인  |  status  서버 상태  |  mcp  소유자용 MCP  |  lead  리드용 서비스 MCP  |  relay  수동 전달")
    commands = ("start", "doctor", "inspect", "manage", "setup", "serve", "status", "account-add", "account-remove", "mcp", "lead", "relay")
    parser.add_argument("command", nargs="?", choices=commands, default="start" if interactive and not argsv else "serve")
    parser.add_argument("--home", type=Path, help="Private state directory.")
    parser.add_argument("--backend", choices=("macos", "mirroring", "droid", "aside", "cdp", "connector"))
    parser.add_argument("--app-path", help="macOS Pickle.app path (default /Applications/Pickle.app).")
    parser.add_argument("--adb-serial", help="Android ADB device serial for --backend droid.")
    parser.add_argument("--droidpod-url", help="DroidPod Remote MCP URL for --backend droid.")
    parser.add_argument("--droidpod-key-file", help="Owner-only DroidPod MCP key file in a private directory.")
    parser.add_argument("--aside-profile", help="Aside Browser profile UUID for --backend aside.")
    parser.add_argument("--chrome-profile", help="Chrome profile directory (Default, Profile 1, ...) for --backend cdp.")
    parser.add_argument("--cdp-port", type=int, help=f"Loopback Chrome DevTools port for --backend cdp (default {DEFAULT_CDP_PORT}).")
    parser.add_argument("--url", help="Target https://www.pickle.com/ URL for browser modes.")
    parser.add_argument("--workspace", help="Absolute project folder for local MCP manipulation or connector workers.")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--allow-exec", action="store_true")
    parser.add_argument("--require-idle", action="store_true", help="Refuse startup if unfinished jobs exist.")
    parser.add_argument("--no-workspace", action="store_true", help="Serve without the saved workspace for this run.")
    parser.add_argument("--public-host", help="Exact host name for the worker listener.")
    parser.add_argument("--port", type=int)
    parser.add_argument("--worker-port", type=int)
    parser.add_argument("--chat-wait", type=int)
    parser.add_argument("--dispatch-cap", type=int)
    parser.add_argument("--account-cap", type=int)
    parser.add_argument("--account", help="Worker/device/browser account alias.")
    args = parser.parse_args(argsv)
    if any(p is not None and not 1 <= p <= 65535 for p in (args.port, args.worker_port)):
        parser.error("Choose API ports from 1 to 65535.")
    if args.command != "serve" and (args.require_idle or args.public_host or args.no_workspace):
        parser.error("--require-idle, --public-host and --no-workspace are serve options.")
    if args.no_workspace and (args.workspace or args.allow_write or args.allow_exec):
        parser.error("--no-workspace conflicts with workspace options.")
    if args.command in ("mcp", "lead"):
        import client
        if args.home:
            os.environ[MODEL.upper() + "_HOME"] = str(args.home.expanduser().absolute())
        if args.port:
            os.environ[MODEL.upper() + "_PORT"] = str(args.port)
        client.serve(sys.stdin.buffer, sys.stdout.buffer, lead=args.command == "lead")
        return
    if args.aside_profile is not None and not ASIDE_PROFILE.fullmatch(args.aside_profile):
        parser.error("Pass a valid Aside UUID to --aside-profile.")
    if args.chrome_profile is not None and not CHROME_PROFILE.fullmatch(args.chrome_profile):
        parser.error("Pass Default or Profile N to --chrome-profile.")
    if args.cdp_port is not None and not validate_cdp_port(args.cdp_port):
        parser.error("Pass a valid loopback port (1..65535) to --cdp-port.")
    home = (args.home or Path(os.getenv(MODEL.upper() + "_HOME") or server.DEFAULT_HOME)).expanduser().absolute()
    os.environ[MODEL.upper() + "_HOME"] = str(home)
    if args.backend == "mirroring":
        from device_bridge import MIRRORING_APP
        if args.app_path or sys.platform != "darwin" or not Path(MIRRORING_APP).is_dir():
            parser.error("iPhone 미러링이 설치된 Mac에서 --app-path 없이 사용하세요.")
        args.backend, args.app_path = "macos", MIRRORING_APP
    if args.command == "relay":
        from relay import run_relay
        current = read_config(home)
        listener_ports(args, current)
        return run_relay(home, {**current, "worker_port": args.worker_port}, args.account or DEFAULT_ACCOUNT)
    if args.command in ("account-add", "account-remove"):
        if not args.account or not valid_account(args.account):
            parser.error("Pass --account with a valid lowercase alias.")
        if args.account == DEFAULT_ACCOUNT:
            parser.error("Use setup to configure the default account.")
        current = read_config(home)
        if args.command == "account-add":
            backend = current.get("backend", "connector")
            for option, required in ((args.aside_profile, "aside"), (args.chrome_profile or args.cdp_port, "cdp"),
                                     (args.app_path, "macos"), (args.adb_serial or args.droidpod_url or args.droidpod_key_file, "droid")):
                if option is not None and backend != required:
                    parser.error(f"현재 연결 방식은 {backend}입니다. {required} 계정은 해당 방식으로 설정한 뒤 추가하세요.")
            if args.url and backend not in targets.BROWSERS:
                parser.error("--url requires a browser backend.")
        if current:
            backend = current["backend"]
            if backend in ("macos", "droid", "aside", "cdp"):
                with server.instance(home):
                    if read_config(home) != current:
                        parser.error("Settings changed before updating the account.")
                    if server.Ledger(home / "jobs.sqlite3").device_busy():
                        parser.error("Finish or cancel pending device work before changing pool.")
                    group = "browser_accounts" if backend in targets.BROWSERS else "device_accounts"
                    named = current.setdefault(group, {})
                    if args.command == "account-add":
                        if args.account in named:
                            parser.error("Account already exists. Remove it before changing the target.")
                        if backend in targets.BROWSERS:
                            named[args.account] = {k: v for k, v in (("url", args.url), ("cdp_port", args.cdp_port))
                                                   if v is not None}
                            if args.aside_profile:
                                current.setdefault("aside_profiles", {})[args.account] = args.aside_profile
                            if args.chrome_profile:
                                current.setdefault("chrome_profiles", {})[args.account] = args.chrome_profile
                        else:
                            named[args.account] = {k: getattr(args, k) for k in targets.NATIVE_FIELDS
                                                   if getattr(args, k) is not None}
                    else:
                        if args.account not in named:
                            parser.error("Unknown account for this backend.")
                        del named[args.account]
                        if backend in targets.BROWSERS:
                            for profiles in ("aside_profiles", "chrome_profiles"):
                                current.get(profiles, {}).pop(args.account, None)
                    write_config(home, current)
                print(f"Updated {backend} pool account: {args.account}")
                return
        return run_server([args.command, args.account])
    current = read_config(home)
    listener_ports(args, current)
    for key, fallback in (("chat_wait", 60), ("dispatch_cap", None), ("account_cap", None)):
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
    selected = [kind for kind, enabled in (
        ("aside", args.aside_profile), ("cdp", args.chrome_profile or args.cdp_port),
        ("droid", args.adb_serial or args.droidpod_url or args.droidpod_key_file),
        ("macos", args.app_path)) if enabled]
    if len(selected) > 1 or (args.backend and selected and args.backend != selected[0]):
        parser.error("연결 방식과 일치하는 기기 또는 브라우저 옵션만 지정하세요.")
    default_backend = selected[0] if selected else current.get("backend") or (
        "macos" if discover_macos_app() else "connector")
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
    targets.select_default(config, args)
    if args.workspace is not None:
        server.check_workspace_path(parser, args.workspace, home)
        if args.command == "setup" or guided:
            try:
                server.Workspace(args.workspace)
            except ValueError as exc:
                parser.error(server.workspace.REASONS.get(str(exc), str(exc)))
        if current.get("workspace") != args.workspace:
            config.pop("allow_write", None)
            config.pop("allow_exec", None)
        config["workspace"] = args.workspace
    if args.allow_write:
        config["allow_write"] = True
    if args.allow_exec:
        config["allow_exec"] = True
    if (args.allow_write or args.allow_exec) and not config.get("workspace"):
        parser.error("--allow-write and --allow-exec require --workspace.")
    if args.allow_exec and not config.get("allow_write"):
        parser.error("--allow-exec requires --allow-write.")
    if config.get("allow_exec") and not args.no_workspace and sys.platform != "darwin":
        parser.error("--allow-exec requires macOS sandbox-exec.")
    validate_options(config)
    session_profiles(config)
    if args.command == "doctor":
        return diagnose(home, config)
    if args.command == "inspect":
        from device_bridge import DeviceBridge, DeviceError
        if config["backend"] not in ("droid", "macos"):
            parser.error("기기 점검에는 --backend droid 또는 --backend mirroring 을 선택하세요.")
        if config["backend"] == "droid" and not (config.get("adb_serial") or config.get("droidpod_url")):
            connected = discover_adb_devices()
            if len(connected) != 1:
                parser.error("adb devices에서 USB 디버깅을 승인한 기기 한 대를 --adb-serial로 지정하세요.")
            config["adb_serial"] = connected[0][0]
        target = next((t for t in targets.resolve(config) if t.account == (args.account or DEFAULT_ACCOUNT)), None)
        if not target:
            parser.error("등록된 계정을 선택하세요.")
        # Do not initialize a ledger, open an app, send input or print private screen text.
        with tempfile.TemporaryDirectory() as tmp:
            bridge = DeviceBridge(target, Path(tmp).resolve() / "inspection")
            try:
                if target.adb_serial:
                    bridge.check_installation()
                state = bridge.status()
            except DeviceError as exc:
                state = {"ready": False, "code": exc.code}
            finally:
                bridge.close()
        code = state["code"]
        print(json.dumps({"account": target.account, "transport": target.transport, "ready": state["ready"],
                          "code": code, "hint": SESSION_HELP.get(code) or server.HINTS.get(code)}, ensure_ascii=False))
        if not state["ready"]:
            raise SystemExit(1)
        return
    if args.command == "manage":
        if not interactive:
            parser.error("manage는 대화형 터미널에서 실행하세요.")
        return manage_accounts(home, config)
    if guided:
        start_menu(current, config, args)
    if args.url and config["backend"] not in targets.BROWSERS:
        parser.error("--url requires --backend aside or cdp.")
    if config["backend"] == "droid" and not (config.get("adb_serial") or config.get("droidpod_url")):
        devices = discover_adb_devices()
        if len(devices) == 1 and (guided or args.command == "setup"):
            config["adb_serial"] = devices[0][0]
    targets.check_worker_host(args.public_host, config["backend"])
    targets.resolve(config)
    if args.command == "setup" or guided:
        initialize(home)
        with server.instance(home):
            if read_config(home) != current:
                parser.error("Settings changed before saving setup.")
            if guided:
                select_ports(config)
            if current != config:
                if current and server.Ledger(home / "jobs.sqlite3").device_busy():
                    parser.error("Finish or cancel pending device work before changing setup.")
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
    if args.require_idle:
        values.append("--require-idle")
    if args.public_host:
        values += ["--public-host", args.public_host]
    if config.get("dispatch_cap") is not None:
        values += ["--pickle-cap", str(config["dispatch_cap"])]
    if config.get("account_cap") is not None:
        values += ["--account-cap", str(config["account_cap"])]
    if config.get("workspace") and not args.no_workspace:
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
