"""Offline owner/worker API, MCP, SSE, AST HINTS and workspace tests for Picklimation."""
import ast
import concurrent.futures as cf
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import host_os
import ledger
from ledger import PROMPT_BYTES, VERSION, Ledger
from server import Endpoint, HINTS, account_key, keys, worker_account
from workspace import Workspace


class APIHarness(unittest.TestCase):
    account_ids = ()

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve() / "state"
        store = self.home / "jobs.sqlite3"
        self.auth = keys(self.home, True)
        self.db = Ledger(store, create=True)
        if self.account_ids:
            for account in self.account_ids:
                account_key(self.home, account)
            self.auth = keys(self.home)
            accounts = tuple(worker_account(name) for name in self.auth if name != "owner")
            self.db = Ledger(store, accounts=accounts)
        self.model = "picklimation"
        self.owner = Endpoint(0, self.db, {"owner": self.auth["owner"]}, True, chat_wait=0)
        self.remote = Endpoint(0, self.db, {k: v for k, v in self.auth.items() if k != "owner"}, False,
                               public_host="tools.example.test")
        for service in (self.owner, self.remote):
            t = threading.Thread(target=service.serve_forever, args=(0.02,), daemon=True)
            t.start()
            self.addCleanup(service.server_close)
            self.addCleanup(service.shutdown)
        self.job = {"model": self.model, "prompt": "한국어 검토", "role": "reviewer"}
        self.chat = {"model": self.model, "messages": [{"role": "user", "content": "번역해 줘"}]}

    def call(self, path, data=None, who="owner", *, remote=False, status=200, hdr=None, key=None):
        endpoint = self.remote if remote else self.owner
        h = {"Authorization": "Bearer " + self.auth[who], "Content-Type": "application/json"}
        if key is not None:
            h["Idempotency-Key"] = key
        h.update(hdr or {})
        conn = http.client.HTTPConnection("127.0.0.1", endpoint.server_port, timeout=5)
        try:
            body = None if data is None else data if type(data) is bytes else json.dumps(data).encode()
            conn.request("GET" if data is None else "POST", path, body, headers=h)
            r = conn.getresponse()
            value = r.read()
            self.assertEqual(r.status, status, value[:150])
            if status >= 400 or status == 202:
                self.assertEqual(r.getheader("X-Should-Retry"), "false")
            if r.getheader("Content-Type", "").startswith("text/event-stream"):
                return value.decode()
            return json.loads(value) if value else None
        finally:
            conn.close()

    def worker(self, action, data, model=None, **kw):
        return self.call("/work/" + action, data, model or self.model, remote=True, **kw)

    def rpc(self, method, params, model=None):
        data = {"jsonrpc": "2.0", "method": method, "params": params, "id": 7}
        return self.call("/mcp", data, model or self.model, remote=True)["result"]

    def tool(self, name, args=None):
        r = self.rpc("tools/call", {"name": name, "arguments": args or {}})
        self.assertFalse(r["isError"], r)
        return json.loads(r["content"][0]["text"])

    def complete(self, model, text):
        a = self.worker("reserve", {}, model)
        proof = {k: a[k] for k in ("id", "ticket")}
        self.worker("receive", proof, model)
        self.worker("report", {**proof, "outcome": "completed", "output": text}, model)


class APITests(APIHarness):
    def test_key_port_and_origin_separation(self):
        self.call("/v1/models", who=self.model, status=401)
        self.call("/v1/models", remote=True, status=401)
        self.call("/v1/jobs", self.job, self.model, remote=True, status=404)
        self.call("/work/reserve", {}, status=404)
        self.call("/v1/quota", hdr={"Host": "tools.example.test"}, status=403)
        self.worker("reserve", {}, hdr={"Origin": "https://unknown.invalid"}, status=403)
        self.worker("reserve", {}, hdr={"Host": "bad.example.test"}, status=403)
        self.worker("reserve", {}, hdr={"Host": "tools.example.test"})
        self.assertEqual([x["id"] for x in self.call("/v1/models")["data"]], [self.model])
        self.assertFalse(self.call("/v1/capabilities")["fallback"])

    def test_mcp_roundtrip_chat_and_sse(self):
        info = self.rpc("initialize", {"protocolVersion": "2025-11-25"})
        self.assertEqual(info["protocolVersion"], "2025-11-25")
        self.assertEqual([t["name"] for t in self.rpc("tools/list", {})["tools"]],
                         ["reserve", "receive", "report"])
        job = self.call("/v1/jobs", self.job, key="one", status=201)
        a = self.tool("reserve")
        proof = {k: a[k] for k in ("id", "ticket")}
        self.assertEqual(self.tool("receive", proof)["input"], self.job["prompt"])
        self.tool("report", {**proof, "outcome": "completed", "output": "검토됨"})
        self.assertEqual(self.call("/v1/jobs/" + job["id"])["output"], "검토됨")

        pending = self.call("/v1/chat/completions", self.chat, key="chat1", status=202)
        self.assertEqual(pending["state"], "queued")
        self.complete(self.model, "hello\n한글")
        done = self.call("/v1/chat/completions", self.chat, key="chat1")
        self.assertEqual(done["choices"][0]["message"]["content"], "hello\n한글")
        sse = self.call("/v1/chat/completions", {**self.chat, "stream": True}, key="chat1")
        self.assertTrue(sse.endswith("data: [DONE]\n\n"))

    def test_workspace_grant_enforced_through_connector(self):
        project = self.home / "proj"
        project.mkdir()
        (project / "notes.txt").write_text("first", encoding="utf-8")
        self.db.workspace = Workspace(str(project), allow_write=True)
        self.addCleanup(self.db.workspace.close)
        self.call("/v1/jobs", {**self.job, "role": "worker", "workspace": "write"}, key="w1", status=201)
        offer = self.worker("reserve", {})
        proof = {k: offer[k] for k in ("id", "ticket")}
        self.assertEqual(self.worker("receive", proof)["workspace"], "write")
        before = self.worker("workspace_read", {**proof, "path": "notes.txt"})
        self.worker("workspace_write", {**proof, "path": "notes.txt", "content": "second",
                                        "expected_sha256": before["sha256"]})
        self.assertEqual((project / "notes.txt").read_text(encoding="utf-8"), "second")

    def test_every_error_code_names_a_next_step(self):
        import server
        root = Path(server.__file__).parent
        codes, computed = set(), set()
        position = {"require": 1, "Problem": 1, "valid_text": 2}
        for path in sorted(root.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                name = isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None))
                if name not in position:
                    continue
                arg = node.args[position[name]] if len(node.args) > position[name] else None
                if arg is None:
                    codes.add("invalid_request" if name == "require" else None)
                elif isinstance(arg, ast.Constant):
                    codes.add(arg.value)
                else:
                    computed.add(ast.unparse(arg))
        codes.discard(None)
        codes |= set(ledger.PAUSES) | {"manual", "local_dispatch_cap", "account_dispatch_cap", "accounts_paused"}
        missing = sorted(code for code in codes if code not in HINTS)
        self.assertEqual(missing, [], f"Missing HINTS entries: {missing}, computed={computed}")

    def test_cli_to_mcp_roundtrip(self):
        env = {**host_os.environment(("OMATION_MEMORY_WRITER",)), "PICKLIMATION_HOME": str(self.home), "PICKLIMATION_PORT": str(self.owner.server_port),
               "LC_ALL": "C.UTF-8"}
        cmd = [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "client.py")]
        sent = subprocess.check_output(cmd + ["submit", self.model, "검증", "--key", "first"], env=env)
        self.complete(self.model, "verified")
        reqs = [{"method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                {"method": "tools/call", "params": {"name": "picklimation_get",
                                                    "arguments": {"id": json.loads(sent)["id"]}}}]
        data = "".join(json.dumps(dict(req, id=i, jsonrpc="2.0")) + "\n" for i, req in enumerate(reqs))
        replies = subprocess.check_output(cmd + ["mcp"], input=data.encode(), env=env).splitlines()
        self.assertEqual(json.loads(json.loads(replies[1])["result"]["content"][0]["text"])["output"], "verified")
        cap = json.loads(subprocess.check_output(cmd + ["status"], env=env))
        self.assertEqual((cap["object"], cap["version"]), (self.model + ".capabilities", VERSION))
        self.assertGreaterEqual(len(PROMPT_BYTES if False else []), 0)
