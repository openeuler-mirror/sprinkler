import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.base import no_pass as no_pass_module
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature


class NoPassMigrationTest(unittest.TestCase):
    def test_request_from_args(self):
        args = get_args_parser().parse_args(
            ["-no-pass", "-hwpw", "p1", "-rtpw", "p2", "-jobs", "4", "-showpw"])
        request = no_pass_module._request_from_args(args)
        self.assertEqual(request.feature, "no_pass")
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["hwpw"], "p1")
        self.assertEqual(request.options["rtpw"], "p2")
        self.assertEqual(request.options["jobs"], 4)
        self.assertTrue(request.options["showpw"])

    def test_handler_runs_no_pass_check_and_captures_output(self):
        request = RunRequest(
            feature="no_pass", targets=(local_target("cpu_os"),),
            options={"showpw": True})

        def fake_check(args):
            print("config shown", args.showpw)

        with patch.object(no_pass_module, "no_pass_check", side_effect=fake_check):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertIn("config shown True", result.data["output"])

    def test_handler_rejects_remote_target(self):
        target = ConnectionTarget(
            name="192.0.2.1", host="192.0.2.1", meta={"kind": "cpu_os"})
        request = RunRequest(feature="no_pass", targets=(target,), options={})
        result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertIn("local targets only", result.errors[0])

    def test_cli_wrapper_uses_request(self):
        args = get_args_parser().parse_args(["-no-pass", "-showpw"])
        with patch.object(no_pass_module, "no_pass_check",
                          side_effect=lambda _args: print("shown")) as check, \
             redirect_stdout(io.StringIO()) as output:
            rc = no_pass_module.no_pass_request_execute(args)
        self.assertEqual(rc, 0)
        self.assertTrue(check.call_args.args[0].showpw)
        self.assertIn("shown", output.getvalue())

    def test_no_pass_is_registered(self):
        from sprinkler.execution import list_features
        self.assertIn("no_pass", {spec.name for spec in list_features()})


if __name__ == "__main__":
    unittest.main()
