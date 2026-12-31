#!/usr/bin/env python3
"""CLI-Anything (2cli) frontend for Picklimation / Pickle2api."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import os
import re
import sys
import time
import uuid

import host_os
import client
import local_mcp
import service_proxy

SHORT = "pickle"
CLI_NAME = "Picklimation"
DEFAULT_KEY_TTL = 3600
FINAL_STATES = (
    "completed",
    "failed",
    "uncertain",
    "cancelled",
    "expired",
    "blocked",
    "quota_exhausted",
    "login_required",
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_QUOTA = 4
EXIT_APPROVAL = 5

_AUTH_CODES = {"login_required", "unauthorized", "droidpod_unauthorized", "droidpod_key_invalid"}
_QUOTA_CODES = {"quota_exhausted", "local_dispatch_cap", "account_dispatch_cap", "exec_limit"}
_APPROVAL_CODES = {
    "action_approval_required",
    "blocked",
    "device_action_forbidden",
    "macos_accessibility_denied",
    "macos_automation_denied",
    "write_denied",
    "exec_denied",
    "workspace_disabled",
    "workspace_denied",
    "workspace_paused",
}
_USAGE_CODES = {
    "invalid_arguments",
    "invalid_request",
    "invalid_prompt",
    "context_length_exceeded",
    "invalid_id",
    "invalid_account",
    "invalid_ttl",
    "invalid_wait",
    "invalid_workspace",
    "unknown_model",
    "invalid_file",
}


class CliUsageError(ValueError):
    """Local CLI input/validation error mapped to exit code 2."""


def exit_code_for_code(code: str | None) -> int:
    if code in _AUTH_CODES:
        return EXIT_AUTH
    if code in _QUOTA_CODES:
        return EXIT_QUOTA
    if code in _APPROVAL_CODES:
        return EXIT_APPROVAL
    if code in _USAGE_CODES:
        return EXIT_USAGE
    return EXIT_ERROR


def _read_stdin_text(in_stream: object, limit: int) -> str:
    buf = getattr(in_stream, "buffer", None)
    if buf is not None:
        raw = buf.read(limit + 4)
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CliUsageError("Standard input must be valid UTF-8.") from exc
    else:
        text = str(in_stream.read(limit + 1))  # type: ignore[attr-defined]
    if len(text.encode("utf-8")) > limit:
        raise CliUsageError(f"Standard input exceeds {limit} UTF-8 bytes.")
    return text


def _read_file_block(path_str: str) -> str:
    p = Path(path_str).expanduser()
    try:
        resolved = p.resolve(strict=True)
    except OSError as exc:
        raise CliUsageError(f"File not found: {path_str}") from exc
    if not resolved.is_file():
        raise CliUsageError(f"Expected regular file: {path_str}")
    try:
        with resolved.open("rb") as source:
            raw = source.read(client.MAX_PROMPT + 1)
    except OSError as exc:
        raise CliUsageError(f"Cannot read file: {path_str}") from exc
    if b"\x00" in raw or len(raw) > client.MAX_PROMPT:
        raise CliUsageError(f"File must be UTF-8 text of at most {client.MAX_PROMPT} bytes: {path_str}")
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CliUsageError(f"File must be valid UTF-8: {path_str}") from exc
    return f'<file path="{resolved}">\n{content}\n</file>'


def compose_prompt(positional: str | None, files: list[str], in_stream: object) -> str:
    is_tty = bool(getattr(in_stream, "isatty", lambda: False)())
    blocks = []
    total = 0
    for filename in files:
        block = _read_file_block(filename)
        total += len(block.encode("utf-8"))
        if total > client.MAX_PROMPT:
            raise CliUsageError(f"Combined prompt exceeds {client.MAX_PROMPT} UTF-8 bytes.")
        blocks.append(block)
    stdin_text = ""
    if positional == "-":
        stdin_text = _read_stdin_text(in_stream, client.MAX_PROMPT).strip()
        if not stdin_text:
            raise CliUsageError("Standard input (-) is empty.")
        positional_clean = ""
    else:
        positional_clean = (positional or "").strip()
        if not is_tty:
            stdin_text = _read_stdin_text(in_stream, client.MAX_PROMPT).strip()

    if positional_clean and stdin_text:
        blocks.append(f"<stdin>\n{stdin_text}\n</stdin>")
        blocks.append(positional_clean)
    elif positional_clean:
        blocks.append(positional_clean)
    elif stdin_text:
        blocks.append(stdin_text)

    combined = "\n\n".join(blocks).strip()
    if not combined:
        raise CliUsageError("Prompt is empty. Pass text, pipe stdin, or attach -f <file>.")
    if "\0" in combined or len(combined.encode("utf-8")) > client.MAX_PROMPT:
        raise CliUsageError(f"Combined prompt exceeds {client.MAX_PROMPT} UTF-8 bytes.")
    return combined


def _emit(out_stream: object, obj: object, json_mode: bool) -> None:
    if json_mode:
        print(client.encode(obj), file=out_stream)  # type: ignore[arg-type]
    elif isinstance(obj, dict) and "output" in obj and isinstance(obj["output"], str):
        print(obj["output"], file=out_stream)  # type: ignore[arg-type]
    else:
        print(json.dumps(obj, ensure_ascii=False, indent=2), file=out_stream)  # type: ignore[arg-type]


def _emit_error(err_stream: object, code: str, message: str, extra: dict | None = None) -> None:
    payload: dict[str, object] = {"error": {"code": code, "message": message}}
    if extra:
        payload["error"].update(extra)  # type: ignore[union-attr]
    print(client.encode(payload), file=err_stream)  # type: ignore[arg-type]


def _run_ask(args: dict, in_stream: object, out_stream: object, err_stream: object) -> int:
    if args["timeout"] <= 0 or (args["no_wait"] and args.get("output")):
        raise CliUsageError("Use a positive timeout and omit --output with --no-wait.")
    prompt = compose_prompt(args.get("prompt"), list(args.get("files") or []), in_stream)
    key = args.get("key")
    if key is None:
        key = f"cli-{uuid.uuid4().hex[:16]}"
    submit_args: dict[str, object] = {
        "model": client.MODELS[0],
        "prompt": prompt,
        "key": key,
        "role": args["role"],
        "workspace": args["workspace"],
        "ttl_seconds": args["ttl_seconds"],
    }
    if args.get("account") is not None:
        submit_args["account"] = args["account"]

    job = client.invoke(f"{client.MODELS[0]}_submit", submit_args)
    if args["no_wait"] and job.get("state") not in FINAL_STATES:
        if args["json"]:
            _emit(out_stream, job, True)
        else:
            print(job["id"], file=out_stream)  # type: ignore[arg-type]
        return EXIT_OK

    deadline = time.monotonic() + float(args["timeout"])
    while job.get("state") not in FINAL_STATES:
        rem = deadline - time.monotonic()
        if rem <= 0:
            _emit_error(err_stream, "timeout", f"Timed out waiting for job {job.get('id')}.",
                        {"id": job.get("id"), "state": job.get("state")})
            return EXIT_ERROR
        wait_s = max(1, min(25, int(rem) or 1))
        job = client.invoke(f"{client.MODELS[0]}_get", {"id": job["id"], "wait": wait_s})

    if job.get("state") == "completed":
        out_path = args.get("output")
        if out_path:
            dest = Path(out_path).expanduser().resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(job.get("output", "")) + "\n", encoding="utf-8")
        _emit(out_stream, job, args["json"])
        return EXIT_OK

    code = str(job.get("error") or job.get("state") or "failed")
    _emit_error(err_stream, code, f"Job {job.get('id')} ended with state {job.get('state')}: {code}",
                {"id": job.get("id"), "state": job.get("state")})
    return exit_code_for_code(code)


def _install_cli(args: dict, out_stream: object) -> int:
    bin_dir = Path(args.get("bin_dir") or "~/.local/bin").expanduser().resolve()
    script = str(Path(__file__).resolve())
    name, content = host_os.launcher(SHORT, sys.executable, script)
    shim = bin_dir / name
    existed = os.path.lexists(shim)
    if existed and (not host_os.plain(shim) or not shim.is_file() or shim.stat().st_nlink != 1
                    or shim.stat().st_size != len(content) or shim.read_bytes() != content):
        raise CliUsageError(f"Existing command at {shim} belongs to another installation. Choose --bin-dir.")
    if args.get("uninstall"):
        if existed:
            shim.unlink()
        payload = {"ok": True, "action": "uninstalled", "path": str(shim), "removed": existed}
        if args["json"]:
            print(client.encode(payload), file=out_stream)  # type: ignore[arg-type]
        else:
            print(f"Removed {shim}" if existed else f"Not installed: {shim}", file=out_stream)  # type: ignore[arg-type]
        return EXIT_OK

    if shim.suffix == ".cmd" and re.search(r"%[^%]+%", str(bin_dir)):
        raise CliUsageError("PowerShell expands %NAME% in the launcher path before running it. "
                            "Choose another directory with --bin-dir.")
    if not existed:
        bin_dir.mkdir(parents=True, exist_ok=True)
        with shim.open("xb") as target:
            target.write(content)
    shim.chmod(0o755)
    payload = {"ok": True, "action": "installed", "path": str(shim), "target": script}
    if args["json"]:
        print(client.encode(payload), file=out_stream)  # type: ignore[arg-type]
    else:
        print(f"Installed {shim} -> {script}", file=out_stream)  # type: ignore[arg-type]
    return EXIT_OK


def _run_repl(args: dict, in_stream: object, out_stream: object, err_stream: object) -> int:
    state = {
        "account": args.get("account"),
        "role": args["role"],
        "workspace": args["workspace"],
        "timeout": args["timeout"],
    }
    print(f"{CLI_NAME} REPL (/help, /status, /observe, /device, /control, /exit)", file=err_stream)  # type: ignore[arg-type]
    while True:
        out_stream.write(f"{SHORT}> ")  # type: ignore[attr-defined]
        out_stream.flush()  # type: ignore[attr-defined]
        raw = in_stream.readline()  # type: ignore[attr-defined]
        if not raw:
            break
        line = raw.strip()
        if not line:
            continue
        if line in ("/exit", "/quit"):
            break
        if line == "/help":
            print("Commands: /status /accounts /quota /device /observe /control <act> /account [alias|clear] /role [r] /workspace [w] /job <id> /runs <id> /cancel <id> /exit", file=out_stream)  # type: ignore[arg-type]
            continue
        try:
            acct = {"account": state["account"]} if state["account"] else {}
            if line == "/status":
                _emit(out_stream, client.status(), False)
            elif line == "/accounts":
                _emit(out_stream, client.invoke(f"{client.MODELS[0]}_accounts", {}), False)
            elif line == "/quota":
                _emit(out_stream, client.invoke(f"{client.MODELS[0]}_quota", {}), False)
            elif line in ("/device", "/device-status"):
                _emit(out_stream, client.invoke(f"{SHORT}_device_status", acct), False)
            elif line == "/observe":
                _emit(out_stream, client.invoke(f"{SHORT}_device_observe", acct), False)
            elif line.startswith("/control "):
                action = line[len("/control "):].strip()
                _emit(out_stream, client.invoke(f"{SHORT}_device_control", {"action": action, **acct}), False)
            elif line.startswith("/account"):
                val = line[len("/account"):].strip()
                if val == "clear":
                    state["account"] = None
                elif val:
                    state["account"] = val
                print(f"account={state['account']}", file=out_stream)  # type: ignore[arg-type]
            elif line.startswith("/role"):
                val = line[len("/role"):].strip()
                if val in client.ROLES:
                    state["role"] = val
                print(f"role={state['role']}", file=out_stream)  # type: ignore[arg-type]
            elif line.startswith("/workspace"):
                val = line[len("/workspace"):].strip()
                if val in ("none", "read", "write", "exec"):
                    state["workspace"] = val
                print(f"workspace={state['workspace']}", file=out_stream)  # type: ignore[arg-type]
            elif line.startswith("/job "):
                jid = line[len("/job "):].strip()
                _emit(out_stream, client.invoke(f"{client.MODELS[0]}_get", {"id": jid}), False)
            elif line.startswith("/runs "):
                jid = line[len("/runs "):].strip()
                _emit(out_stream, client.invoke(f"{client.MODELS[0]}_runs", {"id": jid}), False)
            elif line.startswith("/cancel "):
                jid = line[len("/cancel "):].strip()
                _emit(out_stream, client.invoke(f"{client.MODELS[0]}_cancel", {"id": jid}), False)
            elif line.startswith("/"):
                print("Unknown command. Use /help.", file=err_stream)
            else:
                _run_ask(
                    {
                        "prompt": line,
                        "files": [],
                        "key": None,
                        "account": state["account"],
                        "role": state["role"],
                        "workspace": state["workspace"],
                        "ttl_seconds": DEFAULT_KEY_TTL,
                        "timeout": state["timeout"],
                        "no_wait": False,
                        "json": False,
                        "output": None,
                    },
                    io.StringIO(""),
                    out_stream,
                    err_stream,
                )
        except (ValueError, client.ClientError) as exc:
            msg = exc.data["error"]["message"] if isinstance(exc, client.ClientError) else str(exc)
            print(f"Error: {msg}", file=err_stream)  # type: ignore[arg-type]
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=SHORT, description=f"{CLI_NAME} 2cli ({client.MODELS[0]}).")
    cmds = parser.add_subparsers(dest="command")

    ask = cmds.add_parser("ask", help="Send a prompt, await completion, and print result.")
    ask.add_argument("prompt", nargs="?", default=None, help="Prompt text, or - for stdin.")
    ask.add_argument("-f", "--file", dest="files", action="append", default=[], help="Attach UTF-8 file context.")
    ask.add_argument("--key", help="Explicit idempotency key.")
    ask.add_argument("--account", help="Pin to a worker account.")
    ask.add_argument("--role", choices=client.ROLES, default="worker")
    ask.add_argument("--workspace", choices=("none", "read", "write", "exec"), default="none")
    ask.add_argument("--ttl-seconds", type=int, default=DEFAULT_KEY_TTL)
    ask.add_argument("--timeout", type=int, default=300)
    ask.add_argument("--no-wait", action="store_true")
    ask.add_argument("--json", action="store_true")
    ask.add_argument("-o", "--output", help="Write answer text to file.")

    cmds.add_parser("services", help="List Pickle services, actions and required fields as JSON.")
    lookup = cmds.add_parser("service-get", help="Read the result of a service request without sending again.")
    lookup.add_argument("service", choices=[*service_proxy.SERVICES, "batch"])
    lookup.add_argument("id")
    lookup.add_argument("--index", type=int, default=argparse.SUPPRESS, help="One-based batch index.")
    lookup.add_argument("--contains", default=argparse.SUPPRESS, help="Filter stored rows locally.")
    lookup.add_argument("--wait", type=int, default=0, help="Wait up to 25 seconds.")
    batch = cmds.add_parser("batch", help="Send 1 to 8 related service lookups in one Pickle turn.")
    batch.add_argument("items", help="JSON array of service requests, or - to read stdin.")
    batch.add_argument("--key", default=argparse.SUPPRESS)
    batch.add_argument("--account", default=argparse.SUPPRESS)
    batch.add_argument("--wait", type=int, default=0)
    for name in ("booking", "service"):
        proxy = cmds.add_parser(name, help="네이버 예약 프록시" if name == "booking" else "피클 연결 서비스 프록시")
        if name == "booking":
            proxy.set_defaults(service="booking")
            proxy.add_argument("action", choices=service_proxy.SERVICES["booking"][1])
            proxy.add_argument("place")
        else:
            proxy.add_argument("service", choices=[s for s in service_proxy.SERVICES if s != "booking"])
            proxy.add_argument("action", help="See pickle services for actions and required arguments.")
            proxy.add_argument("query", nargs="?", default=argparse.SUPPRESS)
        options = ("booking_url",) if name == "booking" else ("checkout", "origin", "service_name")
        for option in (*options, "date", "time", "account", "key"):
            proxy.add_argument("--" + option.replace("_", "-"), default=argparse.SUPPRESS)
        proxy.add_argument("--party-size", type=int, default=argparse.SUPPRESS)
        proxy.add_argument("--max-age", type=int, default=argparse.SUPPRESS, help="Accept a recent public lookup, in seconds (0–300).")
        proxy.add_argument("--wait", type=int, default=0, help="Wait up to 25 seconds. Default returns a receipt immediately.")

    repl = cmds.add_parser("repl", help="Start interactive REPL session.")
    repl.add_argument("--account")
    repl.add_argument("--role", choices=client.ROLES, default="worker")
    repl.add_argument("--workspace", choices=("none", "read", "write", "exec"), default="none")
    repl.add_argument("--timeout", type=int, default=300)

    for name in ("status", "accounts", "quota"):
        cmds.add_parser(name).add_argument("--json", action="store_true")

    for name in ("device-status", "observe"):
        p = cmds.add_parser(name)
        p.add_argument("--account", default=argparse.SUPPRESS)
        p.add_argument("--json", action="store_true")

    ctrl = cmds.add_parser("control", help="Run safe local UI navigation action.")
    ctrl.add_argument("action", choices=local_mcp.DEVICE_ACTIONS)
    ctrl.add_argument("--account", default=argparse.SUPPRESS)
    ctrl.add_argument("--json", action="store_true")

    get_p = cmds.add_parser("get")
    get_p.add_argument("id")
    get_p.add_argument("--wait", type=int, default=argparse.SUPPRESS)
    get_p.add_argument("--json", action="store_true")

    cancel_p = cmds.add_parser("cancel")
    cancel_p.add_argument("id")
    cancel_p.add_argument("--json", action="store_true")

    runs_p = cmds.add_parser("runs")
    runs_p.add_argument("id")
    runs_p.add_argument("--after", type=int, default=argparse.SUPPRESS)
    runs_p.add_argument("--json", action="store_true")

    for act in ("pause", "resume"):
        p = cmds.add_parser(act)
        p.add_argument("account")
        p.add_argument("--json", action="store_true")

    inst = cmds.add_parser("install-cli", help=f"Install or uninstall {SHORT} shim in ~/.local/bin.")
    inst.add_argument("--bin-dir", help="Target bin directory (default ~/.local/bin).")
    inst.add_argument("--uninstall", action="store_true")
    inst.add_argument("--json", action="store_true")
    return parser


def main(
    argv: list[str] | None = None,
    *,
    in_stream: object | None = None,
    out_stream: object | None = None,
    err_stream: object | None = None,
) -> int:
    in_s = sys.stdin if in_stream is None else in_stream
    out_s = sys.stdout if out_stream is None else out_stream
    err_s = sys.stderr if err_stream is None else err_stream
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if not raw_argv:
        if getattr(in_s, "isatty", lambda: False)():
            ns = parser.parse_args(["repl"])
        else:
            print(parser.format_help(), end="", file=out_s)  # type: ignore[arg-type]
            return EXIT_OK
    else:
        try:
            ns = parser.parse_args(raw_argv)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE

    args = vars(ns)
    cmd = args.pop("command")
    try:
        for option in ("key", "account"):
            value = args.get(option)
            if value is not None and not value.strip():
                raise CliUsageError(f"--{option} cannot be empty.")
        if cmd in ("services", "service-get", "booking", "service", "batch"):
            if cmd in ("booking", "service", "batch"):
                if cmd == "batch":
                    payload = _read_stdin_text(in_s, client.MAX_PROMPT) if args['items'] == '-' else args['items']
                    args['items'] = client.decode(payload.encode('utf-8'))
                suffix = args.pop("service", "batch")
                args.setdefault("key", "cli-" + uuid.uuid4().hex)
            else:
                suffix = "get" if cmd == "service-get" else "services"
            receipt = client.invoke(f"{SHORT}_proxy_{suffix}", args)
            _emit(out_s, receipt, True)
            state = receipt.get("state")
            return exit_code_for_code(state) if state in FINAL_STATES and state != "completed" else EXIT_OK
        if cmd == "ask":
            return _run_ask(args, in_s, out_s, err_s)
        if cmd == "repl":
            return _run_repl(args, in_s, out_s, err_s)
        if cmd == "install-cli":
            return _install_cli(args, out_s)
        if cmd == "status":
            _emit(out_s, client.status(), args["json"])
            return EXIT_OK
        if cmd == "device-status":
            json_mode = args.pop("json")
            _emit(out_s, client.invoke(f"{SHORT}_device_status", args), json_mode)
            return EXIT_OK
        if cmd == "observe":
            json_mode = args.pop("json")
            _emit(out_s, client.invoke(f"{SHORT}_device_observe", args), json_mode)
            return EXIT_OK
        if cmd == "control":
            json_mode = args.pop("json")
            _emit(out_s, client.invoke(f"{SHORT}_device_control", args), json_mode)
            return EXIT_OK
        if cmd in ("pause", "resume"):
            _emit(out_s, client.account_control(args["account"], cmd), args["json"])
            return EXIT_OK
        if cmd in ("accounts", "quota", "get", "cancel", "runs"):
            json_mode = args.pop("json")
            res = client.invoke(f"{client.MODELS[0]}_{cmd}", args)
            _emit(out_s, res, json_mode)
            return EXIT_OK
    except OSError as exc:
        _emit_error(err_s, "io_error", str(exc))
        return EXIT_ERROR
    except ValueError as exc:
        _emit_error(err_s, "invalid_arguments", str(exc))
        return EXIT_USAGE
    except client.ClientError as exc:
        err_obj = exc.data.get("error", {})
        code = str(err_obj.get("code") or "client_error")
        msg = str(err_obj.get("message") or code)
        _emit_error(err_s, code, msg)
        return exit_code_for_code(code)
    return EXIT_USAGE


if __name__ == "__main__":
    host_os.utf8_streams()
    raise SystemExit(main())
