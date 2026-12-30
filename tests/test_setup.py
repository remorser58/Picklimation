"""Setup, doctor, discovery listing and interactive wizard tests for Pickle2api."""
import http.server
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import api_product as api
from tests.test_browser_bridge import FakeAsideMixin, UUID1


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "pickle2api.py"


class SetupDiscoveryTests(FakeAsideMixin, unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root_tmp = Path(td.name).resolve()
        self.home = self.root_tmp / "home"
        self.bin_dir = self.root_tmp / "bin"
        self.bin_dir.mkdir()
        self.env = {
            **os.environ,
            "PICKLIMATION_HOME": str(self.home),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_cmd(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ENTRY), *args],
            cwd=ROOT, env=self.env, encoding="utf-8", capture_output=True, timeout=10,
        )

    def test_setup_aside_cdp_and_account_pool_management(self):
        res_aside = self.run_cmd("setup", "--backend", "aside", "--aside-profile", UUID1)
        self.assertEqual(res_aside.returncode, 0, res_aside.stderr)
        cfg = api.read_config(self.home)
        self.assertEqual(cfg["backend"], "aside")
        self.assertEqual(cfg["aside_profiles"]["default"], UUID1)

        uuid2 = "00000000-0000-4000-8000-000000000002"
        add = self.run_cmd("account-add", "--account", "team-a", "--aside-profile", uuid2)
        self.assertEqual(add.returncode, 0, add.stderr)
        cfg2 = api.read_config(self.home)
        self.assertEqual(cfg2["aside_profiles"]["team-a"], uuid2)

        rem = self.run_cmd("account-remove", "--account", "team-a")
        self.assertEqual(rem.returncode, 0, rem.stderr)
        self.assertNotIn("team-a", api.read_config(self.home).get("aside_profiles", {}))

        # Switching to cdp validates doctor against loopback /json/version
        class CDPVer(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps({"Browser": "Chrome/131.0"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CDPVer)
        threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        self.assertEqual(api.cdp_listing((httpd.server_port,)), [(httpd.server_port, "Chrome/131.0")])
        res_cdp = self.run_cmd("setup", "--backend", "cdp", "--cdp-port", str(httpd.server_port))
        self.assertEqual(res_cdp.returncode, 0, res_cdp.stderr)
        doc_ok = self.run_cmd("doctor")
        self.assertEqual(doc_ok.returncode, 0, doc_ok.stdout + doc_ok.stderr)

    def test_select_ports_and_aside_listing_discovery(self):
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        self.addCleanup(busy.close)
        busy_port = busy.getsockname()[1]
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            cfg = {"port": busy_port, "worker_port": other.getsockname()[1]}
        with mock.patch("builtins.input", return_value="1"), mock.patch("sys.stdout", io.StringIO()):
            api.select_ports(cfg)
        self.assertNotEqual(cfg["port"], busy_port)

        aside_bin = self._make_fake_aside(self.bin_dir, self.root_tmp / "s.json", self.root_tmp / "l.log")
        with mock.patch("browser_bridge.aside_command", return_value=aside_bin):
            rows = api.aside_listing()
        self.assertEqual(rows, [(UUID1, "Work", True)])
