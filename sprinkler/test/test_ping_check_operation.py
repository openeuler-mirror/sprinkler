import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from sprinkler.operations.ping_check import run_ping_check


class PingCheckOperationTest(unittest.TestCase):
    def test_returns_structured_remote_result_without_console_output(self):
        outcome = {
            "ranks": [4],
            "modes": ["h2d", "d2h"],
            "pairs": [{"kind": "intra_h2d"}, {"kind": "intra_d2h"}],
            "targets": [SimpleNamespace()],
            "results": [{"ok": True, "target": "CPU->NPU4"},
                        {"ok": False, "target": "NPU4->CPU", "error_type": "ping"}],
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sprinkler.operations.ping_check.run_remote_ping_check",
                   return_value=outcome) as remote:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = run_ping_check({"ip": "192.0.2.1"}, "4", mode="h2d,d2h")

        args = remote.call_args.args[0]
        self.assertEqual(args.ip, "192.0.2.1")
        self.assertEqual(args.rank, "4")
        self.assertEqual(remote.call_args.kwargs["mode"], "h2d,d2h")
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(result["operation"], "ping_check")
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {
            "modes": ["h2d", "d2h"],
            "ranks": [4],
            "targets": 1,
            "total": 2,
            "passed": 1,
            "failed": 1,
        })
        self.assertEqual(result["results"], outcome["results"])

    def test_mode_is_optional(self):
        outcome = {
            "ranks": [4, 5],
            "modes": ["h2d", "d2h", "d2d"],
            "pairs": [],
            "targets": [SimpleNamespace()],
            "results": [],
        }
        with patch("sprinkler.operations.ping_check.run_remote_ping_check",
                   return_value=outcome) as remote:
            result = run_ping_check({"ip": "192.0.2.1"}, "4,5")
        self.assertIsNone(remote.call_args.kwargs["mode"])
        self.assertEqual(result["summary"]["modes"], ["h2d", "d2h", "d2d"])
        self.assertFalse(result["ok"])

    def test_target_is_validated(self):
        for target in ({}, {"user": "root"}, {"bogus": "x"}):
            with self.subTest(target=target), self.assertRaises(ValueError):
                run_ping_check(target, "4")


if __name__ == "__main__":
    unittest.main()
