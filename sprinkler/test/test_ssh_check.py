import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.runtime.general import ssh_check as ssh_check_module
from sprinkler.connect.targets import ConnectionTarget
from sprinkler.execution import RunRequest, run_feature
from sprinkler.mcp_adapter import request_from_tool_arguments


def _target(kind="cpu_os"):
    return ConnectionTarget(
        name="192.0.2.1", host="192.0.2.1", user="root", password="pw",
        meta={"kind": kind})


def _check_result(ok=True):
    return {
        "ok": ok, "target": "192.0.2.1", "host": "192.0.2.1",
        "port": 22, "user": "root", "cmd": "echo __SPRINKLER_SSH_OK__",
        "rc": 0 if ok else 1, "error_type": "" if ok else "auth",
        "stdout": "", "stderr": "", "elapsed": 0.1,
        "reason": "login ok" if ok else "denied", "category": "ok" if ok else "auth",
        "sheet": "", "subsystem": "cpu_os", "asset_category": "cpu",
        "endpoint": "os", "tcp_ok": None, "ssh_ok": ok,
    }


class SshCheckTest(unittest.TestCase):
    def test_build_request(self):
        args = get_args_parser().parse_args(
            ["-ssh-check", "-target-type", "cpu-os", "-ip", "192.0.2.1"])
        request = ssh_check_module._build_request(args, [_target()])
        self.assertEqual(request.feature, "ssh_check")
        self.assertEqual(request.connection_type, "ssh_os")
        self.assertEqual(request.targets[0].host, "192.0.2.1")

    def test_handler_uses_ssh_check_runner(self):
        target = _target()
        request = RunRequest(feature="ssh_check", targets=(target,),
                             connection_type="ssh_os")
        with patch.object(ssh_check_module.SSHCheckRunner, "run",
                          return_value=[_check_result()]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(run.call_args.args[0], [target])

    def test_execute_builds_request_and_uses_runner(self):
        args = get_args_parser().parse_args(["-ssh-check", "-ip", "192.0.2.1"])
        target = _target()
        with patch.object(ssh_check_module.SSHCheckTargetSelector, "targets",
                          return_value=[target]), \
             patch.object(ssh_check_module, "SSHCheckRunner") as runner_cls, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            runner_cls.return_value.run.return_value = [_check_result()]
            self.assertEqual(ssh_check_module.execute(args), 0)
            self.assertIn("192.0.2.1", output.getvalue())
        request = runner_cls.call_args.kwargs["args"]
        self.assertEqual(request.feature, "ssh_check")
        self.assertEqual(request.targets, (target,))

    def test_mcp_target_kind_is_preserved(self):
        request = request_from_tool_arguments("ssh_check", {
            "targets": [{"host": "192.0.2.1", "kind": "cpu_bmc"}]})
        self.assertEqual((request.targets[0].meta or {})["kind"], "cpu_bmc")

    def test_mcp_ssh_check_does_not_fall_back_to_local(self):
        with self.assertRaisesRegex(ValueError, "does not support local"):
            request_from_tool_arguments("ssh_check", {})


if __name__ == "__main__":
    unittest.main()
