"""Offline tests for /v1/responses create, retrieve, cancel, SSE and keyless deduplication."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

import api_product as api
from ledger import Ledger
from server import Endpoint, keys


class ResponsesAPITests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve() / "state"
        self.auth = keys(self.home, True)
        self.db = Ledger(self.home / "jobs.sqlite3", create=True)
        self.srv = Endpoint(0, self.db, {"owner": self.auth["owner"]}, True,
                            chat_wait=0, keyless=True, product=True)
        self.srv.daemon_threads = False
        threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.db.halt)

    def req(self, path, data=None, method=None, headers=None, status=200):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
        self.addCleanup(conn.close)
        hdrs = {"Authorization": "Bearer " + self.auth["owner"], "Content-Type": "application/json"}
        hdrs.update(headers or {})
        body = None if data is None else json.dumps(data).encode()
        conn.request(method or ("GET" if data is None else "POST"), path, body, headers=hdrs)
        res = conn.getresponse()
        raw = res.read()
        self.assertEqual(res.status, status, raw[:200])
        if res.getheader("Content-Type", "").startswith("text/event-stream"):
            return raw.decode(), res
        return json.loads(raw) if raw else None, res

    def test_background_retrieve_cancel_and_stream(self):
        created, res = self.req("/v1/responses", {
            "model": api.ALIAS, "input": "질문", "instructions": "한국어", "background": True,
            "metadata": {"source": "test"},
        }, headers={"Idempotency-Key": "r1"})
        self.assertEqual(created["status"], "queued")
        self.assertEqual(created["model"], "picklimation")
        rid = created["id"]
        self.assertTrue(rid.startswith("resp_"))

        # Conflict on metadata mismatch with same Idempotency-Key
        err, _ = self.req("/v1/responses", {
            "model": api.ALIAS, "input": "질문", "instructions": "한국어", "background": True,
            "metadata": {"source": "other"},
        }, headers={"Idempotency-Key": "r1"}, status=409)
        self.assertEqual(err["error"]["code"], "response_metadata_conflict")

        # Complete via connector worker
        offer = self.db.offer("picklimation")
        self.db.accept("picklimation", offer["id"], offer["ticket"])
        self.db.finish("picklimation", offer["id"], offer["ticket"], "completed", "응답 완료")
        got, _ = self.req("/v1/responses/" + rid)
        self.assertEqual(got["status"], "completed")
        self.assertEqual(got["output"][0]["content"][0]["text"], "응답 완료")

        # Cancel background queued job
        queued, _ = self.req("/v1/responses", {"model": "picklimation", "input": "취소할 작업", "background": True},
                             headers={"Idempotency-Key": "r2"})
        cancelled, _ = self.req(f"/v1/responses/{queued['id']}/cancel", {}, headers={})
        self.assertEqual(cancelled["status"], "cancelled")
        streamed, _ = self.req("/v1/responses", {"model": "picklimation", "input": "질문", "instructions": "한국어",
                                                  "stream": True, "background": True, "metadata": {"source": "test"}},
                               headers={"Idempotency-Key": "r1"})
        self.assertIn("event: response.completed", streamed)
