"""Offline service proxy contracts across the owner, lead and worker interfaces."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import api_product
import server
from tests.test_api import APIHarness


BOOKING = "/v1/pickle/booking"
SEARCH = {"action": "search", "place": "서울역 한식"}
SECONDARY = "account.secondary"


class ServiceProxyTests(APIHarness):
    account_ids = ("secondary",)

    def setUp(self):
        with patch.dict("os.environ", OMATION_MEMORY_WRITER="off"):
            super().setUp()
        self.auth.update(server.keys(self.home, include_lead=True))
        self.owner.auth["lead"] = self.auth["lead"]

    def lead_rpc(self, method, **params):
        return self.call("/mcp", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, "lead")

    def lead(self, name, **arguments):
        result = self.lead_rpc("tools/call", name=name, arguments=arguments)["result"]
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def test_lead_key_only_exposes_service_tools_for_default_account(self):
        tools = self.lead_rpc("tools/list")["result"]["tools"]
        names = {tool["name"] for tool in tools}
        self.assertIn("pickle_proxy_booking", names)
        self.assertTrue(all(n == "pickle_ready" or n.startswith("pickle_proxy_") for n in names))
        for tool in tools:
            self.assertNotIn("account", tool["inputSchema"]["properties"])
        self.call("/v1/device/status", who="lead", status=403)
        self.call(BOOKING, SEARCH, "lead", key="denied", status=403)
        self.worker("reserve", {}, "lead", status=401)
        for name, args in (("pickle_device_send", {"prompt": "test", "key": "device"}),
                           ("pickle_proxy_booking", dict(SEARCH, account="secondary", wait=0))):
            reply = self.lead_rpc("tools/call", name=name, arguments=args)
            self.assertEqual(reply["error"]["code"], -32602)
        self.assertFalse(self.worker("reserve", {})["available"])
        self.assertFalse(self.worker("reserve", {}, SECONDARY)["available"])

    def test_secondary_reply_cannot_make_default_ready_or_refresh_its_reply(self):
        self.call("/v1/jobs", dict(self.job, account="secondary"), key="secondary", status=201)
        self.complete(SECONDARY, "secondary reply")
        owner = self.call("/v1/readiness")
        self.assertEqual(owner["ready_accounts"], ["secondary"])
        self.assertTrue(owner["provider_live_verified"])
        ready = self.lead("pickle_ready")
        self.assertFalse(ready["ready"])
        self.assertFalse(ready["provider_live_verified"])
        self.assertIsNone(ready["reply_seen_at"])
        self.assertEqual(ready["code"], "connector_requires_worker")
        self.assertEqual(ready["hint"], api_product.SESSION_HELP[ready["code"]])

        with patch.object(self.owner.activity, "_clock", return_value=1000) as clock:
            self.call("/v1/jobs", dict(self.job, account="default"), key="default", status=201)
            self.complete(self.model, "default reply")
            self.assertTrue(self.lead("pickle_ready")["ready"])
            clock.return_value += api_product.WORKER_FRESH_SECONDS + 1
            self.call("/v1/jobs", dict(self.job, account="secondary"), key="later", status=201)
            self.complete(SECONDARY, "new reply")
            lead = self.lead("pickle_ready")
            self.assertFalse(lead["ready"])
            self.assertEqual(lead["reply_seen_at"], 1000)
            self.assertEqual(self.call("/v1/readiness")["reply_seen_at"], clock.return_value)
            self.db.account_control("default", True)
            self.assertEqual(self.lead("pickle_ready")["code"], "manual")
            self.assertTrue(self.call("/v1/readiness")["ready"])

    def test_same_key_and_query_do_not_cross_scope_or_account(self):
        owner = self.call(BOOKING, dict(SEARCH, account="default"), key="same", status=201)
        other = self.call(BOOKING, dict(SEARCH, account="secondary"), key="other", status=201)
        lead = self.lead("pickle_proxy_booking", **SEARCH, key="same", wait=0)
        self.assertEqual(len({owner["id"], other["id"], lead["id"]}), 3)
        self.complete(SECONDARY, '{"options":[{"name":"private"}]}')
        self.assertFalse(self.worker("reserve", {}, SECONDARY)["available"])
        for job in (owner, other):
            result = self.lead_rpc("tools/call", name="pickle_proxy_get",
                                   arguments={"service": "booking", "id": job["id"], "wait": 0})["result"]
            self.assertTrue(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"])["error"]["code"], "not_found")
        self.complete(self.model, '{"options":[]}')
        self.complete(self.model, '{"options":[{"name":"lead answer"}]}')
        self.assertEqual(self.lead("pickle_proxy_get", **lead["next"], wait=0)["options"][0]["name"], "lead answer")

    def test_concurrent_keys_share_one_turn_and_replay_but_cannot_change_arguments(self):
        def submit(i):
            return self.lead("pickle_proxy_booking", **SEARCH, key=f"read-{i}", wait=0)

        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs = list(pool.map(submit, range(10)))
        self.assertEqual(len({j["id"] for j in jobs}), 1)
        self.assertCountEqual([j["delivery"] for j in jobs], ["submitted"] + ["joined"] * 9)
        self.complete(self.model, '{"options":[{"name":"식당"}]}')
        for i, job in enumerate(jobs):
            replay = submit(i)
            self.assertEqual((replay["id"], replay["delivery"]), (job["id"], "replay"))
            self.assertEqual(replay["options"][0]["name"], "식당")
        cached = self.lead("pickle_proxy_booking", **SEARCH, key="cached", max_age=60, wait=0)
        self.assertEqual((cached["id"], cached["delivery"]), (jobs[0]["id"], "cached"))
        joined = next(i for i, job in enumerate(jobs) if job["delivery"] == "joined")
        for key in (f"read-{joined}", "cached"):
            result = self.lead_rpc("tools/call", name="pickle_proxy_booking",
                                   arguments=dict(SEARCH, place="다른 식당", key=key, wait=0))["result"]
            self.assertTrue(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"])["error"]["code"], "idempotency_conflict")
        self.assertFalse(self.worker("reserve", {})["available"])
        fresh = self.lead("pickle_proxy_booking", **SEARCH, key="fresh", wait=0)
        self.assertNotEqual(fresh["id"], cached["id"])

    def test_payment_history_is_never_shared_and_cannot_be_cached(self):
        query = {"action": "history", "query": "지난달", "account": "default"}
        path = "/v1/pickle/pay"
        first = self.call(path, query, key="pay-1", status=201)
        second = self.call(path, query, key="pay-2", status=201)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.call(path, query, key="pay-1")["id"], first["id"])
        self.call(path, dict(query, query="이번 달"), key="pay-1", status=409)
        self.call(path, dict(query, max_age=30), key="pay-3", status=400)

    def run_relay(self, text):
        api_product.write_config(self.home, {
            "schema": 1, "provider": self.model, "backend": "connector",
            "port": self.owner.server_port, "worker_port": self.remote.server_port,
        })
        command = Path(api_product.__file__).with_name("pickle2api.py")
        return subprocess.check_output(
            [sys.executable, "-B", str(command), "relay", "--home", str(self.home)],
            input=text, encoding="utf-8", timeout=5,
        )

    def test_relay_only_reports_confirmed_answer_and_stops_after_one_job(self):
        job = self.lead("pickle_proxy_booking", **SEARCH, wait=0)
        following = self.call("/v1/jobs", self.job, key="following", status=201)
        transcript = self.run_relay('discard\n/done\nn\n{"options":[{"name":"한식당"}]}\n/done\ny\n')
        self.assertIn(SEARCH["place"], transcript)
        self.assertNotIn(self.auth[self.model], transcript)
        result = self.lead("pickle_proxy_get", **job["next"], wait=0)
        self.assertEqual(result["options"][0]["name"], "한식당")
        self.assertEqual(self.call("/v1/jobs/" + following["id"])["state"], "queued")

    def test_relay_eof_after_receipt_marks_delivery_uncertain(self):
        job = self.lead("pickle_proxy_booking", **SEARCH, wait=0)
        self.run_relay("unconfirmed answer\n")
        self.assertEqual(self.call(BOOKING + "/" + job["id"])["state"], "uncertain")
        self.assertFalse(self.worker("reserve", {})["available"])
