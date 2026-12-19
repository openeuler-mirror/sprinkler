import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.checker.serdes import pn as pn_module
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, RunResult, run_feature


class PnCheckMigrationTest(unittest.TestCase):
    def test_request_from_args(self):
        args = get_args_parser().parse_args(
            ["-pn-check", "-udie", "1", "-port-mode", "x4",
             "-ports", "0,2", "-rank", "0-1", "-parallel", "4"])
        request = pn_module._request_from_args(args)
        self.assertEqual(request.feature, "pn_check")
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["udie"], 1)
        self.assertEqual(request.options["port_mode"], "x4")
        self.assertEqual(request.options["pn_ports"], "0,2")
        self.assertEqual(request.options["rank"], "0-1")

    def test_request_handler_calls_legacy_runner_with_options(self):
        request = RunRequest(
            feature="pn_check", targets=(local_target("cpu_os"),),
            options={"rank": "0", "udie": 1, "port_mode": "x4", "pn_ports": "0"})
        with patch.object(pn_module, "pn_check_execute", return_value=0) as execute:
            result = run_feature(request)
        self.assertTrue(result.ok)
        args = execute.call_args.args[0]
        self.assertEqual(args.udie, 1)
        self.assertEqual(args.port_mode, "x4")
        self.assertEqual(args.pn_ports, "0")
        self.assertEqual(args.parallel, request.parallel)

    def test_request_handler_rejects_remote_target(self):
        target = ConnectionTarget(
            name="192.0.2.1", host="192.0.2.1", meta={"kind": "cpu_os"})
        request = RunRequest(feature="pn_check", targets=(target,), options={})
        result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertIn("local targets only", result.errors[0])

    def test_cli_request_wrapper(self):
        args = get_args_parser().parse_args(["-pn-check"])
        with patch.object(pn_module, "run_feature",
                          return_value=RunResult(feature="pn_check", ok=True,
                                                 data={"rc": 0})) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             redirect_stdout(io.StringIO()):
            rc = pn_module.pn_check_request_execute(args)
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.args[0].feature, "pn_check")

    def test_pn_check_is_registered(self):
        from sprinkler.execution import list_features
        self.assertIn("pn_check", {spec.name for spec in list_features()})


if __name__ == "__main__":
    unittest.main()
