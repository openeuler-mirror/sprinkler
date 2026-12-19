import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.base.check_board_id import _request_from_args, execute
from sprinkler.connect.targets import local_target
from sprinkler.execution import RunRequest, run_feature


class CheckBoardIdTest(unittest.TestCase):
    def test_no_target_is_local_and_rank_is_an_option(self):
        args = get_args_parser().parse_args(["-npu-bin-check", "-rank", "0-1"])
        with patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.feature, "check_board_id")
        self.assertEqual(request.options, {"ranks": [0, 1]})

    def test_remote_ip_is_a_target(self):
        args = get_args_parser().parse_args(
            ["-npu-bin-check", "-rank", "0-1", "-ip", "192.0.2.1,192.0.2.2"])
        with patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertEqual([target.host for target in request.targets],
                         ["192.0.2.1", "192.0.2.2"])
        self.assertFalse(any(target.is_local for target in request.targets))

    def test_structured_result_uses_one_path_for_local_target(self):
        request = RunRequest(
            feature="check_board_id", targets=(local_target("cpu_os"),),
            options={"ranks": [0, 1]})
        responses = [{"rc": 0, "stdout": "Board ID : 0x29\n", "stderr": ""}] * 2
        with patch("sprinkler.auto.base.check_board_id.execute_commands",
                   return_value=responses) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["rows"][0]["node"], "localhost")
        self.assertEqual(result.data["rows"][0]["status"], "通过")
        self.assertEqual(result.data["rows"][0]["check"], "分bin一致性检查")
        self.assertEqual(run.call_args.args[1],
                         ["npu-smi info -t board -i 0", "npu-smi info -t board -i 1"])

    def test_invalid_ranks_return_failed_result(self):
        request = RunRequest(
            feature="check_board_id", targets=(local_target("cpu_os"),),
            options={"ranks": ["bad"]})
        result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertTrue(result.errors)

    def test_execute_uses_run_request_and_prints_node_result(self):
        args = get_args_parser().parse_args(
            ["-npu-bin-check", "-rank", "0-1", "-ip", "192.0.2.1"])
        responses = [{"rc": 0, "stdout": "Board ID : 0x29\n", "stderr": ""}] * 2
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sprinkler.auto.base.check_board_id.execute_commands",
                   return_value=responses) as run, \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(execute(args), 0)
            self.assertIn("节点：192.0.2.1", output.getvalue())
            self.assertEqual(run.call_args.args[0].targets[0].host, "192.0.2.1")


if __name__ == "__main__":
    unittest.main()
