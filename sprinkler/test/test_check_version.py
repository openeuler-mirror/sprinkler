import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.runtime.check.check_version import (
    _build_request,
    _run_request,
    check_version_exec,
)
from sprinkler.connect.targets import ConnectionTarget
from sprinkler.execution import run_feature


def _target(kind, host="192.0.2.1"):
    return ConnectionTarget(name=host, host=host, user="Administrator",
                            meta={"kind": kind})


class CheckVersionTest(unittest.TestCase):
    def test_request_uses_ssh_bmc_for_mixed_bmc_targets(self):
        targets = [_target("cpu_bmc"), _target("npu_bmc")]
        args = get_args_parser().parse_args(["-check-version"])
        request = _build_request(args, targets)
        self.assertEqual(request.feature, "check_version")
        self.assertEqual(request.connection_type, "ssh_bmc")
        self.assertEqual(request.targets, tuple(targets))

    def test_handler_returns_structured_results(self):
        request = _build_request(
            get_args_parser().parse_args(["-check-version"]),
            [_target("cpu_bmc"), _target("npu_bmc")])
        results = [
            {"ok": True, "rc": 0, "stdout": "1.0", "stderr": "", "target": "192.0.2.1"},
            {"ok": False, "rc": 1, "stdout": "", "stderr": "denied", "target": "192.0.2.2"},
        ]
        with patch("sprinkler.auto.runtime.check.check_version.execute_commands",
                   return_value=results):
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.targets), 2)
        self.assertTrue(result.errors)

    def test_cli_executes_through_request_path(self):
        args = get_args_parser().parse_args(["-check-version"])
        target = _target("cpu_bmc")
        with patch("sprinkler.auto.runtime.check.check_version._collect_targets",
                   return_value=[target]), \
             patch("sprinkler.auto.runtime.check.check_version.execute_commands",
                   return_value=[{"ok": True, "rc": 0, "stdout": "1.0",
                                  "stderr": "", "target": "192.0.2.1"}]) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(check_version_exec(args), 0)
            self.assertIn("1.0", output.getvalue())
        request = run.call_args.args[0]
        self.assertEqual(request.connection_type, "ssh_bmc")
        self.assertEqual(request.targets[0].host, "192.0.2.1")

    def test_no_targets_still_succeeds(self):
        args = get_args_parser().parse_args(["-check-version"])
        with patch("sprinkler.auto.runtime.check.check_version._collect_targets", return_value=[]), \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(check_version_exec(args), 0)


if __name__ == "__main__":
    unittest.main()
