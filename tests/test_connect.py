"""Offline bootstrap tests for connect.py --prepare and one-time Star prompt."""
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

import connect
import server


MODEL = connect.MODEL
ENV = connect.ENV
ROOT = Path(__file__).resolve().parents[1]
CMD = [sys.executable, "-B", str(ROOT / "connect.py")]


class ConnectTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name).resolve()
        self.state = self.folder / "state"
        self.env = {"HOME": str(self.folder), ENV + "_HOME": str(self.state), "LC_ALL": "C.UTF-8"}

    def test_prepare_creates_private_configs_and_prints_star_once(self):
        out1 = subprocess.check_output(CMD + ["--prepare", "--port", "23456", "--worker-port", "23457",
                                              "--host", "pickle.example.org"],
                                       cwd=self.folder, env=self.env, text=True)
        self.assertIn("https://github.com/remorser58/Picklimation", out1)
        out2 = subprocess.check_output(CMD + ["--prepare", "--port", "23456", "--worker-port", "23457",
                                              "--host", "pickle.example.org"],
                                       cwd=self.folder, env=self.env, text=True)
        self.assertNotIn("https://github.com/remorser58/Picklimation", out2)
        for p in (self.state / "omp.json", self.state / "connector.openapi.json"):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        stored = server.keys(self.state)
        for s in stored.values():
            self.assertNotIn(s, out1 + out2)
        spec = json.loads((self.state / "connector.openapi.json").read_text())
        self.assertEqual(spec["servers"], [{"url": "https://pickle.example.org"}])
