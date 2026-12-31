"""Offline OpenAI Python SDK compatibility test when openai package is installed."""
import json
import threading
import tempfile
import unittest
from pathlib import Path

from ledger import Ledger
from server import Endpoint, keys

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None


@unittest.skipIf(OpenAI is None, "openai SDK not installed")
class SDKIntegrationTests(unittest.TestCase):
    def test_chat_and_responses_with_official_openai_sdk(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td).resolve() / "state"
            auth = keys(home, True)
            db = Ledger(home / "jobs.sqlite3", create=True)
            srv = Endpoint(0, db, {"owner": auth["owner"]}, True, chat_wait=5, keyless=True, product=True)
            t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
            t.start()
            try:
                client = OpenAI(base_url=f"http://127.0.0.1:{srv.server_port}/v1", api_key=auth["owner"],
                                max_retries=0)
                def answer_one(reply):
                    while True:
                        offer = db.offer("picklimation")
                        if offer["available"]:
                            db.accept("picklimation", offer["id"], offer["ticket"])
                            db.finish("picklimation", offer["id"], offer["ticket"], "completed", reply)
                            return

                w1 = threading.Thread(target=answer_one, args=("SDK 응답",), daemon=True)
                w1.start()
                chat = client.chat.completions.create(model="pickle2api",
                                                      messages=[{"role": "user", "content": "안녕"}])
                self.assertEqual(chat.choices[0].message.content, "SDK 응답")
                w1.join(timeout=3)

                w2 = threading.Thread(target=answer_one, args=("Responses 응답",), daemon=True)
                w2.start()
                resp = client.responses.create(model="pickle2api", input="안녕")
                self.assertEqual(resp.output[0].content[0].text, "Responses 응답")
                w2.join(timeout=3)
            finally:
                srv.shutdown()
                srv.server_close()
                db.halt()
