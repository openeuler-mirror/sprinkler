import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature
from sprinkler.network import execute_npu as execute_npu_module


class ExecuteNpuMigrationTest(unittest.TestCase):
    def test_cli_request_requires_local_target(self):
        args = get_args_parser().parse_args(["-execute-npu", "/tmp/commands.txt"])
        request = execute_npu_module._request_from_args(args)
        self.assertEqual(request.feature, "execute_npu")
        self.assertEqual(request.options["command_file"], "/tmp/commands.txt")
        self.assertTrue(request.targets[0].is_local)

    def test_handler_runs_local_execute_npu_and_returns_output(self):
        request = RunRequest(
            feature="execute_npu", targets=(local_target("cpu_os"),),
            options={"command_file": "/tmp/commands.txt"})

        def fake_execute(args):
            print("executed", args.execute_npu)
            return 0

        with patch.object(execute_npu_module, "execute_npu", side_effect=fake_execute):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["rc"], 0)
        self.assertIn("executed /tmp/commands.txt", result.data["output"])

    def test_handler_rejects_remote_targets(self):
        target = ConnectionTarget(
            name="192.0.2.1", host="192.0.2.1", meta={"kind": "cpu_os"})
        request = RunRequest(feature="execute_npu", targets=(target,),
                             options={"command_file": "/tmp/commands.txt"})
        result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertIn("local targets only", result.errors[0])

    def test_request_wrapper_returns_legacy_exit_code(self):
        args = get_args_parser().parse_args(["-execute-npu", "/tmp/commands.txt"])
        with patch.object(execute_npu_module, "execute_npu",
                          side_effect=lambda _args: (print("hello") or 0)), \
             redirect_stdout(io.StringIO()) as output:
            rc = execute_npu_module.execute_npu_request(args)
        self.assertEqual(rc, 0)
        self.assertIn("hello", output.getvalue())

    def test_execute_npu_is_registered(self):
        from sprinkler.execution import list_features
        self.assertIn("execute_npu", {spec.name for spec in list_features()})


if __name__ == "__main__":
    unittest.main()
