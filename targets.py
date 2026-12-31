"""Resolve each account to one physical target before saving or serving."""
from argparse import Namespace
import sys
from pathlib import Path
from urllib.parse import urlsplit

import host_os
from browser_bridge import (ASIDE_PROFILE, CHROME_PROFILE, DEFAULT_CDP_PORT, BrowserError,
                            BrowserTarget, provider_url, validate_cdp_port)
from device_bridge import (DEFAULT_MACOS_APP, DEVICE_SERIAL, DeviceTarget, validate_droidpod_url)
from ledger import DEFAULT_ACCOUNT


BROWSERS = ("aside", "cdp")
NATIVE_FIELDS = ("app_path", "adb_serial", "droidpod_url", "droidpod_key_file")


def check_worker_host(host: str | None, backend: str | None) -> None:
    if host and backend not in (None, "connector"):
        raise SystemExit("원격 작업자 도메인은 connector 전용입니다. 도메인을 빼거나 별도 --home에서 connector를 설정하세요.")


def select_default(config: dict, args: Namespace) -> None:
    """Apply explicit options without inheriting a different device's credentials."""
    if args.adb_serial is not None and (args.droidpod_url is not None or args.droidpod_key_file is not None):
        raise SystemExit("ADB와 DroidPod 중 한 가지 연결 방식만 지정하세요.")
    if args.adb_serial is not None:
        config.pop("droidpod_url", None)
        config.pop("droidpod_key_file", None)
    if args.droidpod_url is not None:
        config.pop("adb_serial", None)
        if args.droidpod_url != config.get("droidpod_url"):
            config.pop("droidpod_key_file", None)
    for key in (*NATIVE_FIELDS, "cdp_port"):
        value = getattr(args, key)
        if value is not None:
            config[key] = value
    url = getattr(args, "browser_url", None) or getattr(args, "url", None)
    if url is not None:
        config["url"] = url
    for kind, profile in (("aside", args.aside_profile), ("chrome", args.chrome_profile)):
        if profile is not None:
            group = kind + "_profiles"
            config[group] = {**config.get(group, {}), DEFAULT_ACCOUNT: profile}


def _browser(config: dict, name: str, entry: dict) -> BrowserTarget:
    kind = config["backend"]
    port = entry.get("cdp_port", DEFAULT_CDP_PORT if name == DEFAULT_ACCOUNT else None)
    aside = config.get("aside_profiles", {}).get(name, entry.get("aside_profile"))
    chrome = config.get("chrome_profiles", {}).get(name, entry.get("chrome_profile"))
    if kind == "aside" and (not isinstance(aside, str) or not ASIDE_PROFILE.fullmatch(aside)):
        raise SystemExit(f"[{name}] --aside-profile에 연결된 프로필 UUID를 지정하세요.")
    if kind == "cdp" and not validate_cdp_port(port):
        raise SystemExit(f"[{name}] 별도 Chrome 디버깅 포트(--cdp-port)를 지정하세요.")
    if chrome is not None and (not isinstance(chrome, str) or not CHROME_PROFILE.fullmatch(chrome)):
        raise SystemExit(f"[{name}] Chrome 프로필을 확인하세요.")
    try:
        url = provider_url(entry.get("url", config.get("url")))
    except BrowserError as exc:
        raise SystemExit(f"[{name}] 대화 주소를 확인하세요. {exc.code}") from None
    return BrowserTarget(kind, account=name, url=url, aside_profile=aside if kind == "aside" else None,
                         chrome_profile=chrome if kind == "cdp" else None, cdp_port=port or DEFAULT_CDP_PORT)


def _device(kind: str, name: str, entry: dict) -> DeviceTarget:
    for field in NATIVE_FIELDS:
        if field in entry and (not isinstance(entry[field], str) or not entry[field].strip()):
            raise SystemExit(f"[{name}] {field} 설정을 확인하세요.")
    if kind == "macos":
        if sys.platform != "darwin":
            raise SystemExit("The macOS backend requires a Mac with Accessibility and osascript.")
        path = entry.get("app_path", DEFAULT_MACOS_APP)
        if name != DEFAULT_ACCOUNT and "app_path" not in entry:
            raise SystemExit(f"[{name}] --app-path에 별도 제어 대상을 지정하세요.")
        return DeviceTarget(kind, account=name, app_path=str(Path(path).expanduser().absolute()))
    serial, url, key = (entry.get(k) for k in NATIVE_FIELDS[1:])
    if url or key:
        if serial or not url or not key or not validate_droidpod_url(url):
            raise SystemExit(f"[{name}] DroidPod URL과 키 파일을 함께 지정하고 ADB 설정을 제거하세요.")
        return DeviceTarget(kind, account=name, droidpod_url=url,
                            droidpod_key_file=str(Path(key).expanduser().absolute()))
    if not serial or not DEVICE_SERIAL.fullmatch(serial):
        raise SystemExit(f"[{name}] adb devices에서 확인한 기기 번호를 --adb-serial로 지정하세요.")
    return DeviceTarget(kind, account=name, adb_serial=serial)


def _identity(target: DeviceTarget | BrowserTarget) -> tuple:
    if isinstance(target, BrowserTarget):
        return (target.transport, target.aside_profile if target.transport == "aside" else target.cdp_port)
    if target.transport == "macos":
        return ("macos",)
    if target.droidpod_url:
        parts = urlsplit(target.droidpod_url)
        try:
            port = parts.port
        except ValueError:
            raise SystemExit("DroidPod 포트 번호를 확인하세요.") from None
        host = "127.0.0.1" if parts.hostname == "localhost" else parts.hostname
        return ("droidpod", host, port or (443 if parts.scheme == "https" else 80), (parts.path or "/mcp").rstrip("/"))
    return ("adb", target.adb_serial)


def resolve(config: dict) -> list[DeviceTarget | BrowserTarget]:
    """Account names cannot make a shared tab, port or device independent."""
    kind = config["backend"]
    if kind == "connector":
        return []
    group = "browser_accounts" if kind in BROWSERS else "device_accounts"
    targets, owners = [], {}
    for name, entry in [(DEFAULT_ACCOUNT, config), *config.get(group, {}).items()]:
        if not host_os.usable_name(name):
            raise SystemExit(f"[{name}] 이 운영체제에서 폴더 이름으로 쓸 수 없는 계정입니다. 다른 이름을 지정하세요.")
        if isinstance(entry, str) and kind in BROWSERS:
            entry = {"url": entry}
        if not isinstance(entry, dict):
            raise SystemExit(f"[{name}] 기기 설정을 확인하세요.")
        target = _browser(config, name, entry) if kind in BROWSERS else _device(kind, name, entry)
        identity = _identity(target)
        if identity in owners:
            raise SystemExit(f"[{name}] {owners[identity]} 계정과 동일한 연결 대상입니다. 별도 기기나 프로필을 지정하세요.")
        owners[identity] = name
        targets.append(target)
    return targets
