"""Print configuration fragments for Picklimation. Never open accounts or edit other tools' settings."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

import host_os
from ledger import VERSION
import omp_profile
from worker import catalog, GUIDE


def omp():
    home = Path(os.getenv("PICKLIMATION_HOME") or "~/.picklimation").expanduser().absolute()
    from api_product import DEFAULT_PORT, read_config
    port = os.getenv("PICKLIMATION_PORT") or str(read_config(home).get("port", DEFAULT_PORT))
    return {"mcpServers": {"picklimation": {
        "command": sys.executable,
        "args": ["-B", str(Path(__file__).resolve().with_name("client.py")), "mcp"],
        "env": {"PICKLIMATION_HOME": str(home),
                "PICKLIMATION_PORT": port},
    }}}


def relocate_omp(previous: dict, current: dict) -> bool:
    """Compare generated launchers, allowing only the installation path to move."""
    env = previous.get("env")
    prefix = "PICKLIMATION"
    if not isinstance(env, dict):
        return False
    home, port = env.get(prefix + "_HOME"), env.get(prefix + "_PORT")
    if (not isinstance(home, str) or not os.path.isabs(home) or not isinstance(port, str)
            or not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535):
        return False
    args = previous.get("args")
    if (not isinstance(args, list) or len(args) != 3 or not isinstance(args[1], str)
            or not Path(args[1]).is_absolute() or Path(args[1]).name != "client.py"):
        return False
    command = previous.get("command")
    if not isinstance(command, str) or not os.path.isabs(command):
        return False
    try:
        if not os.path.samefile(command, current["command"]):
            return False
    except (OSError, ValueError):
        return False
    env.update(current["env"])
    current["command"] = command
    args[1] = current["args"][1]
    return True


def connector(host, workspace="none", skills=False):
    """skills: the server runs with --omp-profile, so receive carries the profile and skill_read exists."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]", host):
        raise ValueError("Use a DNS name without a scheme, port or path")
    base = {"type": "string"}
    payloads = {
        "reserve": {"available": {"type": "boolean"}, "reason": base, "id": base,
                    "ticket": base, "role": base, "accept_by": {"type": "integer"}},
        "receive": {"id": base, "role": base, "deadline": {"type": "integer"},
                    "instructions": base, "input": base, "workspace": base},
        "report": {"id": base, "state": base, "replay": {"type": "boolean"}},
    }
    paths = {}
    for tool in catalog(workspace, skills):
        name = tool["name"]
        schema = dict(tool["inputSchema"])
        if not schema.get("required"):
            schema.pop("required", None)
        shape = {"type": "object"}
        if name in payloads:
            shape.update(properties=payloads[name], additionalProperties=False)
        operation = {"operationId": name, "description": tool["description"],
                     "requestBody": {"required": True, "content": {"application/json": {"schema": schema}}},
                     "responses": {"200": {"description": "Success", "content": {"application/json": {"schema": shape}}},
                                   "default": {"description": "Stop. Do not resend this task."}}}
        paths["/work/" + name] = {"post": operation}
    return {"openapi": "3.0.3", "info": {"title": "Picklimation", "version": VERSION,
                                         "description": omp_profile.GUIDE if skills else GUIDE},
            "servers": [{"url": "https://" + host}],
            "paths": paths, "security": [{"worker_key": []}],
            "components": {"securitySchemes": {"worker_key": {"type": "http", "scheme": "bearer"}}}}


if __name__ == "__main__":
    host_os.utf8_streams()
    ap = argparse.ArgumentParser()
    commands = ap.add_subparsers(dest="target", required=True)
    commands.add_parser("omp")
    commands.add_parser("lead", help="Generic MCP stdio configuration for Pickle-connected services only.")
    spec = commands.add_parser("connector")
    spec.add_argument("host", type=str.lower)
    spec.add_argument("--workspace", choices=("none", "read", "write", "exec"), default="none")
    spec.add_argument("--omp-profile", action="store_true", help="The server runs with --omp-profile.")
    args = ap.parse_args()
    try:
        if args.target == "lead":
            cfg = omp()
            entry = cfg["mcpServers"].pop("picklimation")
            cfg["mcpServers"]["picklimation-lead"] = entry
            entry["args"] = ["-B", str(Path(__file__).resolve().with_name("pickle2api.py")), "lead"]
        else:
            cfg = omp() if args.target == "omp" else connector(args.host, args.workspace, args.omp_profile)
    except ValueError as exc:
        ap.error(str(exc))
    print(json.dumps(cfg, ensure_ascii=False, indent=2))
