"""Keyless Chat Completions deduplication, 504 replay and failure hold tests."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from ledger import Ledger
from server import Endpoint, keys


MODEL = "picklimation"


class KeylessChatTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve() / "state"
        self.auth = keys(self.home, True)
        self.db = Ledger(self.home / "jobs.sqlite3", create=True)
        self.srv = Endpoint(0, self.db, {"owner": self.auth["owner"]}, True, chat_wait=0, keyless=True)
        self.srv.daemon_threads = False
        threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.db.halt)
        self.chat = {"model": MODEL, "messages": [{"role": "user", "content": "질문"}]}

    def post(self, body, status):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("POST", "/v1/chat/completions", json.dumps(body).encode(),
                     {"Authorization": "Bearer " + self.auth["owner"], "Content-Type": "application/json"})
        res = conn.getresponse()
        raw = res.read()
        self.assertEqual(res.status, status, raw[:200])
        return res, json.loads(raw)

    def test_keyless_join_replay_and_SSE(self):
        r1, body1 = self.post(self.chat, 504)
        self.assertEqual(body1["error"]["code"], "still_running")
        self.assertEqual((r1.getheader("X-Should-Retry"), r1.getheader("Retry-After")), ("true", "1"))
        jid = r1.getheader("X-Job-Id")
        self.assertEqual(self.post(self.chat, 504)[0].getheader("X-Job-Id"), jid)
        offer = self.db.offer(MODEL)
        self.db.accept(MODEL, offer["id"], offer["ticket"])
        self.db.finish(MODEL, offer["id"], offer["ticket"], "completed", "완료 응답")
        r2, body2 = self.post({**self.chat, "temperature": 0.5}, 200)
        self.assertEqual((r2.getheader("X-Job-Id"), body2["choices"][0]["message"]["content"]), (jid, "완료 응답"))
