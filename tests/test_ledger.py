"""SQLite WAL, long-poll reserve wakeup and aside/cdp device recovery tests."""
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest

from ledger import Ledger, VERSION, is_device_transport


class LedgerParityTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve()
        self.store = self.home / "jobs.sqlite3"

    def test_wal_enabled_and_version_0_2_0(self):
        self.assertEqual(VERSION, "0.2.0")
        db = Ledger(self.store, create=True)
        with sqlite3.connect(self.store) as raw:
            mode = raw.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")
        self.assertIsNotNone(db.quota())

    def test_long_poll_reserve_wakes_immediately_on_submit_and_resume(self):
        db = Ledger(self.store, create=True)
        holder = {}

        def waiter():
            t0 = time.monotonic()
            holder["offer"] = db.offer("picklimation", wait=3)
            holder["elapsed"] = time.monotonic() - t0

        thread = threading.Thread(target=waiter, daemon=True)
        thread.start()
        time.sleep(0.08)
        job, _ = db.submit("wake-k1", {"model": "picklimation", "prompt": "즉시 기상", "role": "worker"})
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(holder["offer"]["available"])
        self.assertEqual(holder["offer"]["id"], job["id"])
        self.assertLess(holder["elapsed"], 1.5)

        # Resume also wakes a paused offer or runner immediately.
        db.control("picklimation", True)
        res = db.offer("picklimation", wait=0)
        self.assertFalse(res["available"])
        self.assertEqual(res["reason"], "manual")
        db.control("picklimation", False)

    def test_aside_and_cdp_device_bindings_recover_as_uncertain(self):
        bind = "aside:" + hashlib.sha256(b"aside-test").hexdigest()
        self.assertTrue(is_device_transport(bind))
        self.assertTrue(is_device_transport("cdp:" + hashlib.sha256(b"cdp-test").hexdigest()))
        db = Ledger(self.store, create=True, device_binding=bind)
        job, _ = db.submit("b1", {"model": "picklimation", "prompt": "중단 복구", "role": "worker"})
        offer = db.offer("picklimation", transport=bind)
        db.accept("picklimation", offer["id"], offer["ticket"], transport=bind)

        db2 = Ledger(self.store, device_binding=bind)
        db2.recover_device()
        self.assertEqual(db2.get(job["id"])["state"], "uncertain")
        self.assertEqual(db2.quota()["picklimation"]["paused"], "uncertain")
