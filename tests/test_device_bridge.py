"""Offline tests for macOS Accessibility, Android ADB XML and DroidPod Remote MCP bridges."""
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import host_os
from tests import host_support
import api_product
import device_bridge as dbmod
from device_bridge import DeviceBridge, DeviceError, DeviceTarget, classify_texts


SAMPLE_ANDROID_XML = b"""<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" class="android.widget.FrameLayout" package="com.pickle.client" bounds="[0,0][1080,2400]">
    <node index="0" text="\xec\x95\x88\xeb\x85\x95\xed\x95\x98\xec\x84\xb8\xec\x9a\x94" class="android.widget.TextView" package="com.pickle.client" enabled="true" bounds="[40,200][900,300]" />
    <node index="1" resource-id="chat_input" text="" class="android.widget.EditText" package="com.pickle.client" enabled="true" bounds="[40,2100][880,2240]" />
    <node index="2" text="Send" content-desc="Send" class="android.widget.Button" package="com.pickle.client" clickable="true" enabled="true" bounds="[900,2100][1040,2240]" />
  </node>
</hierarchy>
"""


class DeviceBridgeTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.home = self.root / "home"
        host_os.private_directory(self.home)
        self.app = self.root / "Pickle.app"
        self.app.mkdir()

    def test_safety_classification_blocks_payment_and_booking_approvals(self):
        code, ready, marker = classify_texts(["식당 예약을 확정할까요?", "예약 확정"], has_composer=True)
        self.assertEqual((code, ready), ("action_approval_required", False))
        self.assertIn("예약 확정", marker)
        self.assertEqual(classify_texts(["오늘 무료 한도를 모두 사용했어요."])[:2], ("quota_exhausted", False))
        self.assertEqual(classify_texts(["로그인이 필요합니다."])[:2], ("login_required", False))
        self.assertEqual(classify_texts(["답변입니다."])[:2], ("ready", True))

    def test_mirroring_inspection_targets_screen_continuity_and_requires_pickle_identity(self):
        mirror = self.root / "iPhone Mirroring.app"
        mirror.mkdir()
        calls = []

        def inspect(cmd, **kwargs):
            script = Path(cmd[-1]).read_text(encoding="utf-8")
            config, _ = json.JSONDecoder().raw_decode(script.split("const cfg = ", 1)[1])
            calls.append(config)
            self.assertEqual(kwargs["input"], b"")
            view = {"app_open": False, "has_composer": False, "texts": ["private screen text"]}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(view).encode(), stderr=b"")

        output = io.StringIO()
        with (patch.dict("os.environ", PICKLIMATION_HOME=str(self.home), OMATION_MEMORY_WRITER="off"),
              patch.object(api_product.sys, "platform", "darwin"),
              patch.object(dbmod, "MIRRORING_APP", str(mirror)),
              patch.object(dbmod, "osascript_path", return_value="osascript"),
              patch.object(dbmod.subprocess, "run", side_effect=inspect),
              redirect_stdout(output), self.assertRaises(SystemExit) as stopped):
            api_product.run(["inspect", "--backend", "mirroring"])
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["action"], "inspect")
        self.assertTrue(calls[0]["mirroring"])
        self.assertEqual(calls[0]["bundle"], "com.apple.ScreenContinuity")
        self.assertEqual(calls[0]["appId"], "com.pickle.client")
        self.assertIn("피클", calls[0]["identity"])
        self.assertEqual(json.loads(output.getvalue())["code"], "device_app_not_running")
        self.assertNotIn("private screen text", output.getvalue())
        self.assertFalse((self.home / "jobs.sqlite3").exists())

    def test_macos_jxa_passes_prompt_via_stdin_and_deduplicates_by_receipt(self):
        bridge = DeviceBridge(DeviceTarget(transport="macos", app_path=str(self.app)), self.home)
        seen_argv = []
        seen_stdin = []
        secret_prompt = "SECRET_PROMPT_TEXT_NO_ARGV"
        initial = {"app_open": True, "has_composer": True, "texts": ["이전 대화"], "buttons": ["Send"],
                   "turns": [], "window_title": "Pickle"}
        pending = {**initial, "turns": [["user", secret_prompt]], "busy": True}
        completed = {**initial, "texts": ["이전 대화", secret_prompt, "처리 완료!"],
                     "turns": [["user", secret_prompt], ["assistant", "처리 완료!"]], "finished": True}
        responses = iter([initial, {"ok": True}, pending, completed, completed, completed])

        def fake_run(cmd, input=b"", capture_output=True, timeout=15):
            seen_argv.append(cmd)
            if input:
                seen_stdin.append(input.decode("utf-8"))
            payload = next(responses)
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload).encode(), stderr=b"")

        with patch.object(dbmod, "osascript_path", return_value="/usr/bin/osascript"), \
                patch.object(dbmod.subprocess, "run", side_effect=fake_run), \
                patch.object(dbmod.time, "sleep"):
            outcome, text = bridge.ask("job-1", secret_prompt, wait=10)
            self.assertEqual((outcome, text), ("completed", "처리 완료!"))
            # Prompt must travel via stdin, never argv.
            self.assertEqual(seen_stdin, [secret_prompt])
            for args in seen_argv:
                self.assertNotIn(secret_prompt, " ".join(args))
            # Re-asking same job id replays stored receipt without a second send.
            self.assertEqual(bridge.ask("job-1", secret_prompt, wait=10), ("completed", "처리 완료!"))
            self.assertEqual(len(seen_stdin), 1)

    def test_adb_observe_send_and_action_whitelist(self):
        bridge = DeviceBridge(DeviceTarget(transport="droid", adb_serial="emulator-5554"), self.home)
        commands = []

        def fake_adb(*args, timeout=12):
            commands.append(args)
            if args[0] == "get-state":
                return b"device\n"
            if args[:2] == ("exec-out", "cat"):
                return SAMPLE_ANDROID_XML
            return b""

        with patch.object(bridge, "_adb_cmd", side_effect=fake_adb):
            obs = bridge.observe()
            self.assertTrue(obs["ready"])
            self.assertEqual(obs["via"], "adb")
            self.assertEqual(obs["composer_bounds"], "[40,2100][880,2240]")
            bridge.control("scroll_down")
            with self.assertRaises(DeviceError) as refused:
                bridge.control("confirm_payment")
            self.assertEqual(refused.exception.code, "device_action_forbidden")

    def test_send_button_alone_never_authorizes_typing_in_a_form(self):
        bridge = DeviceBridge(DeviceTarget(transport="droid", adb_serial="phone"), self.home)
        for index, label in enumerate((b"feedback", b"", b"message", b"support_chat", b"feedback_message")):
            with self.subTest(label=label):
                screen = SAMPLE_ANDROID_XML.replace(b'chat_input', label).replace(
                    b'class="android.widget.EditText"', b'class="android.widget.EditText" focused="true"')
                writes = []

                def adb(*args, **options):
                    if args[0] == "get-state":
                        return b"device"
                    if args[:2] == ("shell", "settings"):
                        return b"com.android.adbkeyboard/.AdbIME"
                    if args[:2] == ("exec-out", "cat"):
                        return screen
                    if args[:2] in (("shell", "input"), ("shell", "-T")) or options.get("stdin_bytes"):
                        writes.append(args)
                    return b""

                with patch.object(bridge, "_adb_cmd", side_effect=adb):
                    outcome = bridge.ask(f"form-{index}", "개인 요청", wait=2)
                self.assertEqual(writes, [])
                self.assertEqual(outcome, ("failed", None))

    def test_droidpod_loopback_http_observe_and_send(self):
        key_file = self.home / "droidpod.key"
        key_file.write_text("droidpod-token-123456\n", encoding="utf-8")
        key_file.chmod(0o600)
        calls = []
        submitted = []

        class DroidPodStub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                if self.headers.get("Authorization") != "Bearer droidpod-token-123456":
                    self.send_response(401)
                    self.end_headers()
                    return
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = json.loads(raw)
                name = body["params"]["name"]
                calls.append(name)
                if name == "screen_read":
                    out = {"app_open": True, "has_composer": True, "logged_in": True,
                           "texts": ["안녕"], "buttons": ["Send"], "messages": []}
                    if submitted:
                        out["texts"].extend([submitted[-1], "피클 응답 완료"])
                        out["messages"] = [{"role": "user", "text": submitted[-1]},
                                           {"role": "assistant", "text": "피클 응답 완료", "status": "completed"}]
                else:
                    submitted.append(body["params"]["arguments"]["text"])
                    out = {"ok": True}
                resp = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
                    "content": [{"type": "text", "text": json.dumps(out)}], "isError": False
                }}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        srv = HTTPServer(("127.0.0.1", 0), DroidPodStub)
        t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        bridge = DeviceBridge(DeviceTarget(
            transport="droid",
            droidpod_url=f"http://127.0.0.1:{srv.server_port}/mcp",
            droidpod_key_file=str(key_file),
        ), self.home)
        with patch.object(dbmod.time, "sleep"):
            outcome, output = bridge.ask("job-dp-1", "테스트 요청", wait=10)
        self.assertEqual((outcome, output), ("completed", "피클 응답 완료"))
        host_support.assert_private(self, bridge.receipt_path)
        self.assertEqual(submitted, ["테스트 요청"])

    def test_unmatched_or_unfinished_screen_is_uncertain_and_never_replayed(self):
        initial = {"app_open": True, "has_composer": True, "texts": ["이전 대화"], "buttons": ["Send"]}
        question = "서울 날씨"
        user = {"role": "user", "text": question}
        answer = {"role": "assistant", "text": "답변", "complete": True}
        cases = [
            {"texts": ["이전 대화", "네트워크 연결이 끊겼습니다"]},
            {"assistant_texts": ["다른 대화"], "done": True},
            {"messages": [answer]},
            {"messages": [{**user, "text": "서울날씨"}, answer]},
            {"messages": [user, {"role": "assistant", "text": "미완성"}]},
            {"messages": [user, {**answer, "status": "failed"}]},
            {"messages": [user, answer, user, answer]},
            {"messages": [user, {**answer, "partial": True}]},
            {"messages": [user, {"role": "assistant", "text": "서울 날씨", "status": "completed"}]},
        ]
        for number, change in enumerate(cases):
            with self.subTest(change=change):
                bridge = DeviceBridge(DeviceTarget(transport="droid", droidpod_url="https://phone.example/mcp",
                                                   droidpod_key_file=str(self.home / "remote.key")), self.home)
                delivered = []
                def remote(name, args):
                    if name == "input_and_send":
                        delivered.append(args["text"])
                        return {"ok": True}
                    screen = dict(initial)
                    if "messages" in change:
                        screen["messages"] = []
                    if delivered:
                        screen.update(change)
                    return bridge._tool_result({"jsonrpc": "2.0", "id": 1, "result": screen}, name)
                ticks = iter(range(100))
                with (patch.object(bridge, "_droidpod_call", side_effect=remote),
                      patch.object(dbmod.time, "sleep"),
                      patch.object(dbmod.time, "monotonic", side_effect=ticks)):
                    for _ in range(2):
                        self.assertEqual(bridge.ask(f"ambiguous-{number}", question, wait=40), ("uncertain", None))
                self.assertEqual(delivered, [question])
