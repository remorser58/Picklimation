"""HTTP/1.1 persistent keep-alive, connection status and readiness tests."""
import http.client
import json
import unittest

import api_product as api
from ledger import VERSION
from tests.test_api import APIHarness


class LinkStatusTests(APIHarness):
    def test_http_1_1_keepalive_reuses_socket_without_state_leak(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.owner.server_port, timeout=5)
        self.addCleanup(conn.close)
        headers = {"Authorization": "Bearer " + self.auth["owner"], "Content-Type": "application/json"}

        # Request 1: JSON capability read
        conn.request("GET", "/v1/capabilities", headers=headers)
        r1 = conn.getresponse()
        r1.read()
        self.assertEqual(r1.status, 200)
        self.assertEqual((r1.getheader("Connection") or "").lower(), "keep-alive")
        sock1 = conn.sock.fileno()

        # Request 2: Submit job on SAME TCP socket
        conn.request("POST", "/v1/jobs", body=json.dumps(self.job), headers={**headers, "Idempotency-Key": "ka-1"})
        r2 = conn.getresponse()
        job = json.loads(r2.read())
        self.assertEqual(r2.status, 201)
        self.assertEqual(conn.sock.fileno(), sock1)

        # Request 3: Complete from connector, verify result via SAME owner keep-alive connection
        self.complete(self.model, "keepalive ok")
        conn.request("GET", "/v1/jobs/" + job["id"], headers=headers)
        r3 = conn.getresponse()
        done = json.loads(r3.read())
        self.assertEqual(r3.status, 200)
        self.assertEqual(done["output"], "keepalive ok")
        self.assertEqual(conn.sock.fileno(), sock1)

        # Request 4: 4xx error closes connection cleanly with X-Should-Retry: false
        conn.request("GET", "/v1/unknown", headers=headers)
        r4 = conn.getresponse()
        r4.read()
        self.assertEqual(r4.status, 404)
        self.assertEqual(r4.getheader("X-Should-Retry"), "false")

    def test_readiness_and_capabilities_reflect_connector_activity(self):
        before = api.readiness(self.db)
        self.assertEqual(before["version"], VERSION)
        self.assertFalse(before["ready"])
        self.worker("reserve", {})
        live = api.readiness(self.db)
        self.assertTrue(live["ready"])
        self.assertFalse(live["provider_live_verified"])
