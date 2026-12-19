import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.connect.smn import _smn_request_from_args, smn_1213_bmc_execute
from sprinkler.connect.targets import ConnectionTarget
from sprinkler.execution import RunRequest, run_feature


def _argv():
    return ["sprinkler", "-cpu-1213-smn", "-ip", "192.0.2.1",
            "-user", "root", "-pwd", "pw", "-index", "0-1", "-cmd", "show x"]


class FakeSmnSession:
    calls = []
    logins = []

    def __init__(self, cmd_type, index, command, args):
        self.cmd_type = cmd_type
        self.index = index
        self.command = command
        self.args = args

    def connect(self, host, port, user, password):
        self.calls.append(("connect", host, port, user, password))

    def login_target(self, slot):
        self.logins.append(slot)
        return True, ""

    def exec_command(self, command):
        self.calls.append(("exec", command))
        return True, "ok\n"

    def close(self):
        self.calls.append(("close",))


class SmnConnectTest(unittest.TestCase):
    def setUp(self):
        FakeSmnSession.calls = []
        FakeSmnSession.logins = []

    def test_request_options_and_targets(self):
        args = get_args_parser().parse_args(_argv()[1:])
        request = _smn_request_from_args(args, "cpu_1213_smn")
        self.assertEqual(request.feature, "cpu_1213_smn_connect")
        self.assertEqual(request.connection_type, "smn_1213_bmc")
        self.assertEqual(request.targets[0].host, "192.0.2.1")
        self.assertEqual(request.options["indexes"], [0, 1])
        self.assertEqual(request.options["command"], "show x")

    def test_handler_runs_indexes_concurrently_through_session(self):
        target = ConnectionTarget(
            name="192.0.2.1", host="192.0.2.1", user="root", password="pw")
        request = RunRequest(
            feature="cpu_1213_smn_connect", targets=(target,),
            options={"command": "show x", "indexes": [0, 1]},
            connection_type="smn_1213_bmc")
        with patch("sprinkler.connect.smn.SmnRunSession", FakeSmnSession):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.targets), 2)
        self.assertEqual(result.data["cmd_type"], "cpu_1213_smn")
        self.assertEqual(sorted(FakeSmnSession.logins), [14, 15])
        self.assertEqual([c for c in FakeSmnSession.calls if c[0] == "exec"],
                         [("exec", "show x"), ("exec", "show x")])

    def test_cli_smn_mode_uses_the_migrated_request_path(self):
        args = get_args_parser().parse_args(_argv()[1:])
        with patch("sprinkler.connect.smn.SmnRunSession", FakeSmnSession), \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(smn_1213_bmc_execute(args), 0)
            self.assertIn("cmd_type=cpu_1213_smn", output.getvalue())
            self.assertIn("show x", output.getvalue())

    def test_smn_requires_remote_target(self):
        args = get_args_parser().parse_args(["-cpu-1213-smn", "-cmd", "show x"])
        with self.assertRaisesRegex(ValueError, "does not support local"):
            _smn_request_from_args(args, "cpu_1213_smn")

    def test_all_smn_modes_are_registered_with_unique_names(self):
        from sprinkler.execution import list_features
        names = {spec.name for spec in list_features()}
        self.assertLessEqual({
            "cpu_1213_smn_connect", "npu_1213_smn_connect", "sfu_com_smn_connect",
            "cpu_bmc_smn_connect", "npu_bmc_smn_connect", "sfu_bmc_smn_connect",
        }, names)


if __name__ == "__main__":
    unittest.main()
