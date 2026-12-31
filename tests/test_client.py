"""Local owner CLI and MCP client tests for Picklimation."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

import host_os
from tests.test_api import APIHarness


ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "client.py"


class ClientTests(APIHarness):
    def _cli(self, *args, check=True):
        env = {**host_os.environment(("OMATION_MEMORY_WRITER",)), "PICKLIMATION_HOME": str(self.home), "PICKLIMATION_PORT": str(self.owner.server_port), "LC_ALL": "C.UTF-8"}
        return subprocess.run(
            [sys.executable, "-B", str(CLIENT), *args],
            cwd=ROOT, env=env, encoding="utf-8", capture_output=True, check=check, timeout=10,
        )

    def test_cli_submit_cancel_and_account_pause_resume(self):
        created = json.loads(self._cli("submit", self.model, "테스트 작업", "--key", "cli-1").stdout)
        self.assertEqual(created["state"], "queued")
        cancelled = json.loads(self._cli("cancel", created["id"]).stdout)
        self.assertEqual(cancelled["state"], "cancelled")

        self._cli("account-pause", "default")
        paused_accounts = json.loads(self._cli("accounts").stdout)
        self.assertEqual(paused_accounts["data"][0]["paused"], "manual")
        self._cli("account-resume", "default")
        resumed_accounts = json.loads(self._cli("accounts").stdout)
        self.assertIsNone(resumed_accounts["data"][0]["paused"])
        self.assertEqual(resumed_accounts["data"][0]["account"], "default")
