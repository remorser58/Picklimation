"""DeviceRunner queue dispatch, cancellation fence and crash recovery tests."""
from pathlib import Path
import tempfile
import unittest

import host_os
from device_queue import DeviceRunner
from ledger import DEFAULT_ACCOUNT, Ledger


class FakeDeviceBridge:
    def __init__(self, binding="macos:" + "a" * 64, answer=("completed", "피클 처리 결과")):
        self.binding = binding
        self.target = type("Target", (), {"transport": binding.split(":")[0], "account": DEFAULT_ACCOUNT})()
        self.answer = answer
        self.asks = []
        self.ready_state = {"ready": True, "code": "ready", "provider": "picklimation",
                            "transport": self.target.transport}

    def status(self):
        return dict(self.ready_state)

    def ask(self, job_id, prompt, wait, cancel_event=None):
        self.asks.append((job_id, prompt, wait))
        if callable(self.answer):
            return self.answer(job_id, prompt, wait, cancel_event)
        return self.answer

    def close(self):
        pass


class DeviceQueueTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve() / "state"
        host_os.private_directory(self.home)
        self.db_path = self.home / "jobs.sqlite3"
        self.bridge = FakeDeviceBridge()
        self.db = Ledger(self.db_path, create=True, device_binding=self.bridge.binding)

    def test_runner_delivers_job_and_recovers_interrupted_turn_as_uncertain(self):
        runner = DeviceRunner(self.db, self.bridge)
        self.assertFalse(runner.once())
        job, _ = self.db.submit("k1", {"model": "picklimation", "prompt": "예약 가능 여부 확인해 줘"})
        self.assertTrue(runner.once())
        finished = self.db.get(job["id"])
        self.assertEqual((finished["state"], finished["output"]), ("completed", "피클 처리 결과"))
        self.assertEqual(len(self.bridge.asks), 1)

        # Simulate a running turn across restart: recover_device marks it uncertain and pauses route.
        j2, _ = self.db.submit("k2", {"model": "picklimation", "prompt": "두 번째 요청"})
        offer = self.db.offer("picklimation", self.bridge.binding)
        self.db.accept("picklimation", offer["id"], offer["ticket"], self.bridge.binding)
        restarted = Ledger(self.db_path, device_binding=self.bridge.binding)
        restarted.recover_device()
        self.assertEqual(restarted.get(j2["id"])["state"], "uncertain")
        self.assertEqual(restarted.quota()["picklimation"]["paused"], "uncertain")

    def test_device_pool_isolates_accounts_and_holds(self):
        bindings = {DEFAULT_ACCOUNT: "droid:" + "a" * 64, "second": "droid:" + "b" * 64}
        db = Ledger(self.home / "pool.sqlite3", create=True, device_binding=bindings)
        b1 = FakeDeviceBridge(bindings[DEFAULT_ACCOUNT], ("completed", "폰 1 응답"))
        b2 = FakeDeviceBridge(bindings["second"], ("quota_exhausted", None))
        r1 = DeviceRunner(db, b1, account=DEFAULT_ACCOUNT)
        r2 = DeviceRunner(db, b2, account="second")
        j1, _ = db.submit("p1", {"model": "picklimation", "prompt": "첫째", "account": DEFAULT_ACCOUNT})
        j2, _ = db.submit("p2", {"model": "picklimation", "prompt": "둘째", "account": "second"})
        self.assertTrue(r1.once())
        self.assertTrue(r2.once())
        self.assertEqual(db.get(j1["id"])["output"], "폰 1 응답")
        self.assertEqual(db.get(j2["id"])["state"], "quota_exhausted")
        accts = {r["account"]: r["paused"] for r in db.accounts_view()["data"]}
        self.assertEqual(accts, {DEFAULT_ACCOUNT: None, "second": "quota_exhausted"})
