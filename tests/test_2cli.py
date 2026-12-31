"""Offline tests for Picklimation CLI-Anything (pickle2cli.py)."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import client
import pickle2cli

JOB = "af438842-cddf-4baf-b1d0-56e3b514d8c0"


class TtyStringIO(io.StringIO):
    def isatty(self) -> bool:
        return True


def run_cli(*args: str, stdin_text: str = "", tty: bool = False) -> tuple[int, str, str]:
    in_s = TtyStringIO(stdin_text) if tty else io.StringIO(stdin_text)
    out_s = io.StringIO()
    err_s = io.StringIO()
    code = pickle2cli.main(list(args), in_stream=in_s, out_stream=out_s, err_stream=err_s)
    return code, out_s.getvalue(), err_s.getvalue()


class Pickle2CliTests(unittest.TestCase):
    def test_empty_key_and_account_never_submit(self) -> None:
        for args in (
            ("ask", "--key", "", "check"),
            ("ask", "--account", "", "check"),
            ("ask", "--no-wait", "--key=", "check"),
            ("ask", "--account", "  ", "check"),
            ("repl", "--account="),
        ):
            with self.subTest(args=args), patch.object(
                client, "invoke", return_value={"id": JOB, "state": "completed", "output": "done"}
            ) as invoke:
                code, out, err = run_cli(*args, stdin_text="question\n/exit\n")
                invoke.assert_not_called()
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["error"]["code"], "invalid_arguments")

    def test_only_omitted_key_and_account_get_defaults(self) -> None:
        with patch.object(client, "invoke", return_value={"id": JOB, "state": "queued"}) as invoke:
            self.assertEqual(run_cli("ask", "--no-wait", "check")[0], 0)
            submitted = invoke.call_args.args[1]
            self.assertRegex(submitted["key"], f"^{client.KEY}$")
            self.assertNotIn("account", submitted)
            self.assertEqual(run_cli("ask", "--no-wait", "--key", "a:1", "--account", "team", "check")[0], 0)
            submitted = invoke.call_args.args[1]
            self.assertEqual((submitted["key"], submitted["account"]), ("a:1", "team"))

    def test_no_args_non_tty_prints_help(self) -> None:
        code, out, err = run_cli()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("observe", out)
        self.assertIn("install-cli", out)

    def test_ask_stdin_file_and_device_commands(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_invoke(name: str, args: dict) -> dict:
            calls.append((name, dict(args)))
            if name == "picklimation_submit":
                return {"id": JOB, "state": "queued"}
            if name == "picklimation_get":
                return {"id": JOB, "state": "completed", "output": "피클 응답"}
            return {"ok": True, "tool": name, "args": args}

        with TemporaryDirectory() as tmp:
            doc = Path(tmp) / "note.txt"
            doc.write_text("file body", encoding="utf-8")
            with patch.object(pickle2cli.client, "invoke", side_effect=fake_invoke):
                code, out, err = run_cli("ask", "--json", "-f", str(doc), "질문", stdin_text="pipe")
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out)["output"], "피클 응답")

                for argv, expected_tool in (
                    (("device-status", "--json"), "pickle_device_status"),
                    (("observe", "--json"), "pickle_device_observe"),
                    (("control", "refresh", "--json"), "pickle_device_control"),
                ):
                    code, out, _ = run_cli(*argv)
                    self.assertEqual((code, json.loads(out)["tool"]), (0, expected_tool))

        self.assertEqual([c[0] for c in calls[:2]], ["picklimation_submit", "picklimation_get"])

    def test_semantic_exit_codes_including_approval_gate(self) -> None:
        code, _, _ = run_cli("ask", "x" * (client.MAX_PROMPT + 1))
        self.assertEqual(code, pickle2cli.EXIT_USAGE)

        for state, err_code, expected_rc in (
            ("login_required", "login_required", pickle2cli.EXIT_AUTH),
            ("quota_exhausted", "quota_exhausted", pickle2cli.EXIT_QUOTA),
            ("blocked", "action_approval_required", pickle2cli.EXIT_APPROVAL),
            ("uncertain", "uncertain", pickle2cli.EXIT_ERROR),
        ):
            with patch.object(
                pickle2cli.client,
                "invoke",
                return_value={"id": JOB, "state": state, "error": err_code},
            ):
                code, _, _ = run_cli("ask", "check")
            self.assertEqual(code, expected_rc)

        with patch.object(
            pickle2cli.client,
            "invoke",
            side_effect=client.ClientError("action_approval_required", "blocked"),
        ):
            code, _, _ = run_cli("control", "refresh")
        self.assertEqual(code, pickle2cli.EXIT_APPROVAL)

    def test_repl_and_install_cli(self) -> None:
        def fake_invoke(name: str, _args: dict) -> dict:
            if name == "pickle_device_observe":
                return {"visible": ["ok"]}
            if name == "picklimation_submit":
                return {"id": JOB, "state": "completed", "output": "완료"}
            return {}

        with patch.object(pickle2cli.client, "invoke", side_effect=fake_invoke):
            code, out, _ = run_cli(stdin_text="/observe\n질문\n/exit\n", tty=True)
        self.assertEqual(code, 0)
        self.assertIn("visible", out)
        self.assertIn("완료", out)

        with TemporaryDirectory() as tmp:
            code, out, _ = run_cli("install-cli", "--bin-dir", tmp, "--json")
            self.assertEqual(code, 0)
            shim = Path(tmp) / ("pickle.cmd" if os.name == "nt" else "pickle")
            self.assertEqual(Path(json.loads(out)["path"]), shim.resolve())
            self.assertTrue(shim.is_file())
            code, out, _ = run_cli("install-cli", "--bin-dir", tmp, "--uninstall", "--json")
            self.assertEqual((code, json.loads(out)["removed"]), (0, True))


if __name__ == "__main__":
    unittest.main()
