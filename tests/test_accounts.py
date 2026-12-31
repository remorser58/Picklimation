"""Worker account pool isolation and cap enforcement tests."""
from pathlib import Path
import tempfile
import unittest

import host_os
from ledger import DEFAULT_ACCOUNT, LEASE, WINDOW, Ledger, Problem


MODEL = "picklimation"
POOL = (DEFAULT_ACCOUNT, "red", "blue")


class AccountTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.path = Path(td.name).resolve() / "state" / "jobs.sqlite3"
        host_os.private_directory(self.path.parent)
        self.now = 200000
        self.db = Ledger(self.path, clock=lambda: self.now, create=True, accounts=POOL, account_cap=1)
        self.task = {"model": MODEL, "prompt": "검토", "ttl_seconds": 86400}

    def reserve(self, account):
        offer = self.db.offer(MODEL, account=account)
        self.assertTrue(offer["available"])
        return offer["id"], offer["ticket"]

    def test_account_pinning_caps_and_holds(self):
        self.db.submit("r", {**self.task, "account": "red"})
        self.db.submit("b", {**self.task, "account": "blue"})
        red = self.reserve("red")
        self.db.accept(MODEL, *red, account="red")
        self.db.finish(MODEL, *red, "completed", "ok", account="red")
        self.assertEqual(self.db.offer(MODEL, account="red")["reason"], "account_dispatch_cap")
        blue = self.reserve("blue")
        self.db.accept(MODEL, *blue, account="blue")
        self.db.finish(MODEL, *blue, "quota_exhausted", account="blue")
        self.assertEqual(self.db.accounts_view()["data"][2]["paused"], "quota_exhausted")
        self.db.account_control("blue", False)
        self.now += WINDOW + 1
        self.assertIsNone(self.db.account_control("red", False)["paused"])
