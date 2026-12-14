"""Owner local MCP manipulation tests: device status/observe/control/send + local workspace."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

import client
from ledger import Ledger
from server import Endpoint, keys
from workspace import Workspace


class LocalMCPTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "memo.txt").write_text("초기 내용\n", encoding="utf-8")
        self.auth = keys(self.home, True)
        self.ws = Workspace(str(self.project), allow_write=True)
        self.addCleanup(self.ws.close)
        self.db = Ledger(self.home / "jobs.sqlite3", create=True, workspace=self.ws)
        self.controls = []

        class StubBridge:
            def status(self):
                return {"ready": True, "code": "ready", "provider": "picklimation", "transport": "macos"}

            def observe(self):
                return {"ready": True, "code": "ready", "provider": "picklimation", "transport": "macos",
                        "texts": ["피클 대기 중"], "buttons": ["Send"], "approval_prompt": None}

            def control(inner, action):
                self.controls.append(action)
                return inner.observe()

        self.db.device_bridges = {"default": StubBridge()}
        self.srv = Endpoint(0, self.db, {"owner": self.auth["owner"]}, True, chat_wait=0, product=True)
        threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.db.halt)
        self._old_home = os.environ.get("PICKLIMATION_HOME")
        self._old_port = os.environ.get("PICKLIMATION_PORT")
        os.environ["PICKLIMATION_HOME"] = str(self.home)
        os.environ["PICKLIMATION_PORT"] = str(self.srv.server_port)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._old_home is None:
            os.environ.pop("PICKLIMATION_HOME", None)
        else:
            os.environ["PICKLIMATION_HOME"] = self._old_home
        if self._old_port is None:
            os.environ.pop("PICKLIMATION_PORT", None)
        else:
            os.environ["PICKLIMATION_PORT"] = self._old_port

    def test_mcp_manipulates_device_and_workspace_safely(self):
        mcp = client.MCP()
        init = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2025-11-25"}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "picklimation-owner")
        names = {t["name"] for t in mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                                                "params": {}})["result"]["tools"]}
        self.assertTrue({"pickle_device_status", "pickle_device_observe", "pickle_device_control",
                         "pickle_device_send", "pickle_workspace_read", "pickle_workspace_write"} <= names)

        def call_tool(name, arguments):
            res = mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": name, "arguments": arguments}})["result"]
            return res["isError"], json.loads(res["content"][0]["text"])

        err, st = call_tool("pickle_device_status", {})
        self.assertFalse(err)
        self.assertTrue(st["ready"])
        err, obs = call_tool("pickle_device_observe", {})
        self.assertFalse(err)
        self.assertEqual(obs["texts"], ["피클 대기 중"])
        err, _ = call_tool("pickle_device_control", {"action": "scroll_down"})
        self.assertFalse(err)
        self.assertEqual(self.controls, ["scroll_down"])
        err, rd = call_tool("pickle_workspace_read", {"path": "memo.txt"})
        self.assertFalse(err)
        self.assertEqual(rd["content"], "초기 내용\n")
        err, _ = call_tool("pickle_workspace_write", {"path": "memo.txt", "content": "수정됨\n",
                                                      "expected_sha256": rd["sha256"]})
        self.assertFalse(err)
        self.assertEqual((self.project / "memo.txt").read_text(encoding="utf-8"), "수정됨\n")
        # Path traversal and secret paths remain blocked.
        err, bad = call_tool("pickle_workspace_read", {"path": "../home/owner.key"})
        self.assertTrue(err)
        self.assertEqual(bad["error"]["reason"], "path_denied")
