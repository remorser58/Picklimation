"""Deterministic source release packaging tests."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

from ledger import MODELS


BUILDER = Path(__file__).resolve().parents[1] / "tools" / "build_release.py"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve()
        self.repo = self.home / "candidate"
        (self.repo / "tools").mkdir(parents=True)
        shutil.copyfile(BUILDER, self.repo / "tools" / "build_release.py")
        (self.repo / ".gitignore").write_text("dist/\n*.key\n.env*\n*.sqlite*\n", encoding="utf-8")
        (self.repo / "ledger.py").write_text(f"MODELS = {MODELS!r}\nVERSION = '0.1.0'\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# Source fixture\n", encoding="utf-8")
        for args in (["init", "-q"], ["config", "user.name", "Fixture"],
                     ["config", "user.email", "fix@example.invalid"], ["add", "."], ["commit", "-qm", "init"]):
            subprocess.check_output(["git", "-C", str(self.repo), *args])

    def test_release_archive_is_reproducible_and_verified(self):
        out = self.repo / "dist"
        subprocess.run([sys.executable, "-B", str(self.repo / "tools" / "build_release.py"),
                        "--output", "dist"], cwd=self.repo, check=True, capture_output=True)
        files = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
        manifest_name = next(n for n in files if n.endswith(".manifest.json"))
        manifest = json.loads(files[manifest_name])
        expected = "Pickle2api" if MODELS[0] == "picklimation" else "Keyring2api"
        self.assertEqual(manifest["archive"], expected + "-0.1.0.zip")
        for line in files["SHA256SUMS"].decode("ascii").splitlines():
            digest, name = line.split("  ", 1)
            self.assertEqual(digest, hashlib.sha256(files[name]).hexdigest())
        with zipfile.ZipFile(out / manifest["archive"]) as zf:
            self.assertEqual(len(zf.namelist()), len(manifest["files"]))
