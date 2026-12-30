"""Setup, persistent configuration, one-time Star prompt and foreground process tests."""
import http.client
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout

import api_product as api
from ledger import MODELS


ROOT = Path(__file__).resolve().parents[1]
MODEL = MODELS[0]
ENTRY = ROOT / (api.ALIAS + ".py")


def ports():
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


class ProductTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve() / "state"
        self.env = {**os.environ, MODEL.upper() + "_HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}

    def command(self, *args):
        return subprocess.run([sys.executable, "-B", str(ENTRY), *args], cwd=ROOT, env=self.env,
                              encoding="utf-8", capture_output=True, timeout=10)

    def test_first_setup_nudges_star_once_and_repeats_stay_quiet(self):
        first = self.command("setup", "--backend", "connector")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn(api.REPO_URL, first.stdout)
        second = self.command("setup", "--backend", "connector")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn(api.REPO_URL, second.stdout)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertFalse(api.nudge_star_once(False))
        self.assertEqual(out.getvalue(), "")

    def test_foreground_product_launch_health_status_and_shutdown(self):
        port, worker = ports()
        init = self.command("setup", "--backend", "connector", "--port", str(port), "--worker-port", str(worker))
        self.assertEqual(init.returncode, 0, init.stderr)
        key = (self.home / "owner.key").read_text(encoding="utf-8").strip()
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        proc = subprocess.Popen([sys.executable, "-B", str(ENTRY), "serve"], cwd=ROOT, env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", **group)
        try:
            deadline = time.monotonic() + 5
            while True:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
                try:
                    conn.request("GET", "/v1/health", headers={"Authorization": "Bearer " + key})
                    res = conn.getresponse()
                    self.assertEqual(res.status, 200)
                    self.assertEqual(json.loads(res.read())["status"], "running")
                    break
                except OSError:
                    if proc.poll() is not None or time.monotonic() >= deadline:
                        self.fail("product did not start")
                    time.sleep(0.03)
                finally:
                    conn.close()
            st = self.command("status")
            self.assertEqual(st.returncode, 1)
            body = json.loads(st.stdout)
            self.assertFalse(body["ready"])
            self.assertEqual(body["object"], api.ALIAS + ".readiness")
            self.assertNotIn(key, st.stdout + st.stderr)
        finally:
            proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
            _, stderr = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertNotIn("Traceback", stderr)
