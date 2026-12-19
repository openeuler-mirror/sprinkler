import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.health.device_online import (
    _request_from_args,
    device_online_check,
    parse_davinci_ids,
    parse_namespace_node,
)
from sprinkler.connect.targets import local_target
from sprinkler.execution import RunRequest, run_feature


def _result(stdout="", ok=True, rc=0, stderr=""):
    return {"ok": ok, "rc": rc, "stdout": stdout, "stderr": stderr,
            "error_type": "" if ok else "command"}


def _request(expected=2):
    return RunRequest(
        feature="device_online", targets=(local_target("cpu_os"),),
        options={"expected_count": expected, "namespace_node_path": "/proc/uda/namespace_node"})


class DeviceOnlineTest(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(parse_davinci_ids("davinci1\ndavinci0\n"), [0, 1])
        self.assertEqual(parse_namespace_node("0 0\n0 1\n\nnext 9\n"), [0, 1])

    def test_no_target_is_local_and_options_come_from_env(self):
        args = get_args_parser().parse_args(["-device-online"])
        with patch.dict(os.environ, {"EXPECTED_COUNT": "2", "NAMESPACE_NODE_PATH": "/tmp/ns"}):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options, {"expected_count": "2", "namespace_node_path": "/tmp/ns"})

    def test_structured_success(self):
        with patch("sprinkler.auto.health.device_online.execute_commands",
                   return_value=[_result("davinci0\ndavinci1\n"),
                                 _result("0 0\n0 1\n")]) as run:
            result = run_feature(_request())
        self.assertTrue(result.ok)
        row = result.data["rows"][0]
        self.assertTrue(row["count_ok"])
        self.assertTrue(row["sequence_ok"])
        self.assertEqual(row["device_ids"], [0, 1])
        self.assertEqual(row["namespace_ids"], [0, 1])
        self.assertEqual(run.call_args.args[1], [
            "ls -1 /dev | grep -E '^davinci[0-9]+$' || true",
            "cat /proc/uda/namespace_node",
        ])

    def test_count_mismatch_fails_before_sequence_check(self):
        with patch("sprinkler.auto.health.device_online.execute_commands",
                   return_value=[_result("davinci0\n"), _result("0 0\n")]) as run:
            result = run_feature(_request(expected=2))
        self.assertFalse(result.ok)
        row = result.data["rows"][0]
        self.assertFalse(row["count_ok"])
        self.assertFalse(row["sequence_checked"])
        self.assertIn("当前仅上线 1 张卡", result.errors[0])
        self.assertEqual(run.call_count, 1)

    def test_bad_namespace_sequence_fails(self):
        with patch("sprinkler.auto.health.device_online.execute_commands",
                   return_value=[_result("davinci0\ndavinci2\n"),
                                 _result("0 0\n0 2\n")]):
            result = run_feature(_request())
        self.assertFalse(result.ok)
        self.assertFalse(result.data["rows"][0]["sequence_ok"])
        self.assertIn("设备上线顺序异常", " ".join(result.errors))

    def test_cli_replays_structured_messages(self):
        args = get_args_parser().parse_args(["-device-online"])
        with patch.dict(os.environ, {"EXPECTED_COUNT": "2",
                                     "NAMESPACE_NODE_PATH": "/tmp/ns"}), \
             patch("sprinkler.auto.health.device_online.execute_commands",
                   return_value=[_result("davinci0\ndavinci1\n"),
                                 _result("0 0\n0 1\n")]), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(device_online_check(args), 0)
            self.assertIn("已成功上线 2 张卡", output.getvalue())
            self.assertIn("设备上线顺序正常", output.getvalue())


if __name__ == "__main__":
    unittest.main()
