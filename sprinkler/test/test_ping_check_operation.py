import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.connect.targets import TargetContext
from sprinkler.operations.ping_check import run_ping_check


class PingCheckOperationTest(unittest.TestCase):
    def test_returns_structured_result_without_console_output(self):
        pairs = [{"kind": "xboard_d2d"}]
        results = [
            {"ok": True, "target": "A->B", "loss_percent": 0},
            {"ok": False, "target": "A->C", "error_type": "ping"},
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sprinkler.operations.ping_check.plan_ping_pairs",
                   return_value=([0, 1], 1, pairs)) as plan, \
                patch("sprinkler.operations.ping_check.PingCheckRunner") as runner_cls:
            runner_cls.return_value.run.return_value = results
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = run_ping_check({"ip": "192.0.2.1,192.0.2.2"}, "xd2d", server="0")

        args = plan.call_args.args[0]
        self.assertIsNone(plan.call_args.args[1])
        self.assertEqual(args.ip, "192.0.2.1,192.0.2.2")
        self.assertEqual(args.mode, "xd2d")
        self.assertEqual(args.local, "0")
        self.assertEqual(args.rank, "0-7")
        runner_cls.assert_called_once_with(args=args, run_log=None)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(result["operation"], "ping_check")
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {
            "mode": "xd2d",
            "ranks": [0, 1],
            "total": 2,
            "passed": 1,
            "failed": 1,
            "skipped_no_topo_mapping": 1,
        })
        self.assertEqual(result["results"], results)

    def test_server_selector_uses_target_index(self):
        args = get_args_parser().parse_args([])
        args.ip = "192.0.2.1,192.0.2.2"
        args.local = "1"
        targets = TargetContext(args).get_local_targets()
        self.assertEqual([target.host for target in targets], ["192.0.2.2"])

    def test_empty_pair_set_is_not_ok(self):
        with patch("sprinkler.operations.ping_check.plan_ping_pairs",
                   return_value=([], 0, [])), \
                patch("sprinkler.operations.ping_check.PingCheckRunner") as runner_cls:
            runner_cls.return_value.run.return_value = []
            result = run_ping_check({"ip": "192.0.2.1,192.0.2.2"}, "ubg")
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"]["total"], 0)

    def test_d2d_requires_explicit_xboard_pair(self):
        with self.assertRaisesRegex(ValueError, "xboard_pair"):
            run_ping_check({"ip": "192.0.2.1,192.0.2.2"}, "d2d")
        with patch("sprinkler.operations.ping_check.plan_ping_pairs",
                   return_value=([], 0, [])), \
                patch("sprinkler.operations.ping_check.PingCheckRunner") as runner_cls:
            runner_cls.return_value.run.return_value = []
            result = run_ping_check(
                {"ip": "192.0.2.1,192.0.2.2"}, "d2d", xboard_pair="0-1")
        self.assertEqual(result["operation"], "ping_check")

    def test_target_and_remote_mode_are_validated(self):
        for target in ({}, {"user": "root"}, {"bogus": "x"}):
            with self.subTest(target=target), self.assertRaises(ValueError):
                run_ping_check(target, "xd2d")
        for mode in ("", "h2d", "d2h", "all", "xd2d,ubg"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                run_ping_check({"ip": "192.0.2.1,192.0.2.2"}, mode)
        with self.assertRaisesRegex(ValueError, "server"):
            run_ping_check({"ip": "192.0.2.1,192.0.2.2"}, "xd2d", server="")


if __name__ == "__main__":
    unittest.main()
