import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.connect.base import ResultProcessor
from sprinkler.connect.connect import _run_mode
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.cli_adapter import request_from_args
from sprinkler.execution import RunRequest, create_request_runner, run_feature


def _result(target=None, cmd="echo hi", stdout="hi\n"):
    return ResultProcessor().make(
        target or local_target("cpu_os"), cmd, True, 0, "", stdout, "", 0.1, "local")


class CpuOsConnectTest(unittest.TestCase):
    def test_request_handler_runs_commands_through_executor(self):
        request = RunRequest(
            feature="cpu_os_connect", targets=(local_target("cpu_os"),),
            options={"commands": ["echo hi", "# comment", "  ", "hostname"]})
        with patch("sprinkler.connect.connect.execute_commands",
                   return_value=[_result(cmd="echo hi"), _result(cmd="hostname")]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(run.call_args.args[1], ["echo hi", "hostname"])
        self.assertEqual(result.data["commands"], ["echo hi", "hostname"])
        self.assertEqual(len(result.targets), 2)

    def test_empty_commands_are_rejected(self):
        request = RunRequest(
            feature="cpu_os_connect", targets=(local_target("cpu_os"),),
            options={"commands": ["# only comment"]})
        with patch("sprinkler.connect.connect.execute_commands") as run:
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertIn("cannot be empty", result.errors[0])
        run.assert_not_called()

    def test_cli_cpu_os_uses_local_request_without_ip(self):
        argv = ["sprinkler", "-cpu-os", "-cmd", "echo hi"]
        args = get_args_parser().parse_args(argv[1:])
        expected = _result()
        with patch("sprinkler.connect.connect.execute_commands",
                   return_value=[expected]) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            rc = _run_mode(args, "cpu_os")
        self.assertEqual(rc, 0)
        self.assertIn("cmd=echo hi", output.getvalue())
        request = run.call_args.args[0]
        self.assertEqual(request.feature, "cpu_os_connect")
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["commands"], ["echo hi"])

    def test_cli_cpu_os_uses_remote_target_when_ip_given(self):
        argv = ["sprinkler", "-cpu-os", "-ip", "192.0.2.1", "-cmd", "echo hi"]
        args = get_args_parser().parse_args(argv[1:])
        target = ConnectionTarget(name="192.0.2.1", host="192.0.2.1")
        expected = _result(target)
        with patch("sprinkler.connect.connect.execute_commands",
                   return_value=[expected]) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO):
            rc = _run_mode(args, "cpu_os")
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.args[0].targets[0].host, "192.0.2.1")


class OtherConnectModesTest(unittest.TestCase):
    MODES = (
        ("cpu-bmc", "cpu_bmc", "ssh_bmc"),
        ("cpu-1213", "cpu_1213", "cpu_1213"),
        ("npu-bmc", "npu_bmc", "ssh_bmc"),
        ("npu-1213", "npu_1213", "npu_1213"),
        ("sfu-bmc", "sfu_bmc", "ssh_bmc"),
        ("sfu-com", "sfu_com", "telnet_com"),
        ("roce-bmc", "roce_bmc", "ssh_bmc"),
        ("roce-com", "roce_com", "telnet_com"),
        ("smn-os", "smn_os", "ssh_os"),
        ("smn-bmc", "smn_bmc", "ssh_os"),
        ("5808-front", "5808_front", "ssh_switch"),
    )

    def test_remote_connect_modes_use_their_connector_type(self):
        for flag, target_type, connection_type in self.MODES:
            with self.subTest(flag=flag):
                args = get_args_parser().parse_args(
                    [f"-{flag}", "-ip", "192.0.2.1", "-cmd", "echo hi"])
                request = request_from_args(
                    args, f"{target_type}_connect", options={"commands": ["echo hi"]})
                self.assertEqual(request.connection_type, connection_type)
                self.assertEqual(request.targets[0].host, "192.0.2.1")
                self.assertEqual((request.targets[0].meta or {})["kind"], target_type)
                self.assertFalse(request.targets[0].is_local)

    def test_non_os_mode_does_not_fall_back_to_local(self):
        args = get_args_parser().parse_args(["-cpu-bmc", "-cmd", "echo hi"])
        with self.assertRaisesRegex(ValueError, "does not support local"):
            request_from_args(args, "cpu_bmc_connect", options={"commands": ["echo hi"]})

    def test_create_runner_uses_request_connection_type(self):
        target = ConnectionTarget(
            name="bmc", host="192.0.2.1", meta={"kind": "cpu_bmc"})
        request = RunRequest(
            feature="cpu_bmc_connect", targets=(target,),
            options={"commands": ["echo hi"]}, connection_type="ssh_bmc")
        with patch("sprinkler.execution.create_runner") as create:
            create_request_runner(request)
        self.assertEqual(create.call_args.kwargs["connection_type"], "ssh_bmc")

    def test_cli_cpu_bmc_uses_migrated_request_path(self):
        argv = ["sprinkler", "-cpu-bmc", "-ip", "192.0.2.1", "-cmd", "echo hi"]
        args = get_args_parser().parse_args(argv[1:])
        with patch("sprinkler.connect.connect.execute_commands",
                   return_value=[_result()]) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO):
            rc = _run_mode(args, "cpu_bmc")
        self.assertEqual(rc, 0)
        request = run.call_args.args[0]
        self.assertEqual(request.connection_type, "ssh_bmc")
        self.assertEqual(request.targets[0].host, "192.0.2.1")

    def test_npu_os_local_targets_and_connector_are_migrated(self):
        argv = ["sprinkler", "-npu-os", "-rank", "0", "-cmd", "hostname"]
        args = get_args_parser().parse_args(argv[1:])
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True):
            request = request_from_args(
                args, "npu_os_connect", options={"commands": ["hostname"]})
        self.assertEqual(request.connection_type, "npu_os")
        self.assertEqual(request.targets[0].name, "npu0")
        self.assertEqual(request.targets[0].host, "npu0")
        self.assertEqual((request.targets[0].meta or {}).get("kind"), "npu_os")

    def test_cli_npu_os_uses_migrated_request_path(self):
        argv = ["sprinkler", "-npu-os", "-rank", "0", "-cmd", "hostname"]
        args = get_args_parser().parse_args(argv[1:])
        with patch("sprinkler.connect.connect.execute_commands",
                   return_value=[_result()]) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO):
            rc = _run_mode(args, "npu_os")
        self.assertEqual(rc, 0)
        request = run.call_args.args[0]
        self.assertEqual(request.connection_type, "npu_os")
        self.assertEqual(request.targets[0].host, "npu0")

    def test_every_connection_mode_has_a_registered_mcp_feature(self):
        from sprinkler.connect.connect import CONNECTION_MODES
        from sprinkler.execution import get_feature

        for mode in CONNECTION_MODES:
            with self.subTest(mode=mode):
                spec = get_feature(f"{mode}_connect")
                self.assertIsNotNone(spec)
                self.assertEqual(spec.connection_type, CONNECTION_MODES[mode]["connection_type"])
                if CONNECTION_MODES[mode].get("target_type"):
                    self.assertEqual(spec.target_type, CONNECTION_MODES[mode]["target_type"])


if __name__ == "__main__":
    unittest.main()
