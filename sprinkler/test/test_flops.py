import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.health.flops import (
    REMOTE_BEGIN,
    REMOTE_CARDS,
    REMOTE_END,
    REMOTE_NOTE,
    REMOTE_SELECTED,
    REMOTE_STDERR,
    _request_from_args,
    flops_check,
)
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature

DMI_TEXT = "\n".join([
    "Device      Execute Times  Duration(ms)  TFLOPS@FP32  Power(W)",
    "------------------------------------------------------------",
    "0           1              12.3          456.7        89.0",
])


def _payload(cards=(0, 1), rc=0):
    lines = [
        f"{REMOTE_NOTE} environment loaded",
        f"{REMOTE_CARDS} {' '.join(str(card) for card in cards)}",
        f"{REMOTE_SELECTED} {' '.join(str(card) for card in cards)}",
    ]
    for card in cards:
        lines.extend([
            f"{REMOTE_BEGIN} {card} {rc}",
            DMI_TEXT,
            REMOTE_STDERR,
            f"{REMOTE_END} {card}",
        ])
    return "\n".join(lines) + "\n"


def _result(stdout="", rc=0, ok=True, stderr=""):
    return {"ok": ok, "rc": rc, "stdout": stdout, "stderr": stderr,
            "error_type": "" if ok else "command"}


class FlopsRequestTest(unittest.TestCase):
    def setUp(self):
        self.argv = ["sprinkler", "-flops", "-rank", "0-1", "-target", "100",
                     "-dmi-type", "bf16"]

    def test_no_target_is_local_and_explicit_options_are_requests(self):
        args = get_args_parser().parse_args(self.argv[1:])
        with patch("sys.argv", self.argv), patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["dmi_type"], "bf16")
        self.assertEqual(request.options["rank"], "0-1")
        self.assertEqual(request.options["target"], 100.0)
        self.assertEqual(request.timeout, 660)

    def test_remote_ip_is_a_target(self):
        argv = ["sprinkler", "-flops", "-ip", "192.0.2.1,192.0.2.2"]
        args = get_args_parser().parse_args(argv[1:])
        with patch("sys.argv", argv), patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertEqual([target.host for target in request.targets],
                         ["192.0.2.1", "192.0.2.2"])
        self.assertNotIn("rank", request.options)

    def test_local_and_remote_build_the_same_command(self):
        commands = []
        request_options = {"dmi_type": "bf16", "rank": "0-1"}
        for target in (local_target("cpu_os"),
                       ConnectionTarget(name="192.0.2.1", host="192.0.2.1")):
            request = RunRequest(feature="flops", targets=(target,), options=request_options)
            with patch("sprinkler.auto.health.flops.execute_commands",
                       return_value=[_result(_payload())]) as run:
                result = run_feature(request)
            self.assertTrue(result.ok)
            commands.append(run.call_args.args[1][0])
        self.assertEqual(commands[0], commands[1])
        self.assertIn("ascend-dmi", commands[0])
        self.assertIn("RANK_LIST=", commands[0])
        self.assertIn("0 1", commands[0])

    def test_structured_result_contains_rows_and_per_node_data(self):
        request = RunRequest(
            feature="flops", targets=(local_target("cpu_os"),),
            options={"dmi_type": "bf16", "rank": "0-1"})
        with patch("sprinkler.auto.health.flops.execute_commands",
                   return_value=[_result(_payload())]):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["passed"], 2)
        self.assertEqual(result.data["total"], 2)
        self.assertEqual(len(result.data["rows"]), 2)
        self.assertEqual(result.data["rows"][0]["compute"], "456.7")
        node = result.data["nodes"][0]
        self.assertEqual(node["node"], "localhost")
        self.assertTrue(node["ok"])
        self.assertEqual(node["compute_label"], "TFLOPS@FP32")
        self.assertEqual(node["cards"], [0, 1])

    def test_card_failure_marks_result_failed(self):
        request = RunRequest(
            feature="flops", targets=(local_target("cpu_os"),), options={"rank": "0-1"})
        stdout = _payload(cards=(0, 1)).replace(f"{REMOTE_BEGIN} 1 0",
                                                f"{REMOTE_BEGIN} 1 7")
        with patch("sprinkler.auto.health.flops.execute_commands",
                   return_value=[_result(stdout, rc=0)]):
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["passed"], 1)
        self.assertEqual(result.data["total"], 2)
        self.assertTrue(result.errors)
        self.assertFalse(result.data["nodes"][0]["ok"])

    def test_invalid_dmi_type_returns_failed_result_without_execution(self):
        request = RunRequest(
            feature="flops", targets=(local_target("cpu_os"),), options={"dmi_type": "bad"})
        with patch("sprinkler.auto.health.flops.execute_commands") as run:
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertIn("不支持的 DMI 算力类型", result.errors[0])
        run.assert_not_called()

    def test_cli_executes_through_shared_request_and_prints_table(self):
        argv = ["sprinkler", "-flops", "-rank", "0"]
        args = get_args_parser().parse_args(argv[1:])
        with patch("sys.argv", argv), \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sprinkler.auto.health.flops.execute_commands",
                   return_value=[_result(_payload(cards=(0,)))]) as run, \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(flops_check(args), 0)
            self.assertIn("TFLOPS@FP32", output.getvalue())
            self.assertIn("节点：localhost", output.getvalue())
            self.assertTrue(run.call_args.args[0].targets[0].is_local)


if __name__ == "__main__":
    unittest.main()
