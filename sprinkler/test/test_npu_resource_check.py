import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.health.npu_resource_check import (
    _request_from_args,
    npu_resource_check,
)
from sprinkler.connect.targets import local_target
from sprinkler.execution import RunRequest, run_feature

NPU_SMI_OUTPUT = "\n".join([
    "| 0 | 2048 / 4096 |",
    "|   | 512 / 1024 |",
    "| 1 | 4096 / 8192 |",
    "|   | 1024 / 2048 |",
]) + "\n"


class NpuResourceCheckTest(unittest.TestCase):
    def test_no_target_is_local(self):
        args = get_args_parser().parse_args(["-npu-check-resource"])
        with patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.feature, "npu_resource_check")

    def test_structured_rows_are_returned(self):
        request = RunRequest(
            feature="npu_resource_check", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_check.execute_commands",
                   return_value=[{"ok": True, "rc": 0, "stdout": NPU_SMI_OUTPUT,
                                  "stderr": "", "error_type": ""}]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        row = result.data["rows"][0]
        self.assertTrue(row["ok"])
        self.assertEqual(row["node"], "localhost")
        self.assertEqual([device["device_id"] for device in row["devices"]], [0, 1])
        self.assertEqual(row["devices"][0]["hbm_used_mb"], 512)
        self.assertEqual(row["devices"][0]["hugepages_total"], 4096)
        self.assertEqual(run.call_args.args[1], ["npu-smi info"])

    def test_command_failure_is_structured(self):
        request = RunRequest(
            feature="npu_resource_check", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_check.execute_commands",
                   return_value=[{"ok": False, "rc": 127, "stdout": "",
                                  "stderr": "npu-smi: not found", "error_type": "command"}]):
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["rows"][0]["error"], "npu-smi: not found")
        self.assertTrue(result.errors)

    def test_cli_prints_device_usage(self):
        args = get_args_parser().parse_args(["-npu-check-resource"])
        with patch("sprinkler.auto.health.npu_resource_check.execute_commands",
                   return_value=[{"ok": True, "rc": 0, "stdout": NPU_SMI_OUTPUT,
                                  "stderr": "", "error_type": ""}]), \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(npu_resource_check(args), 0)
        self.assertIn("NPU 0: HBM-Usage=512/1024 MB", output.getvalue())
        self.assertIn("Hugepages-Usage=2048/4096 pages", output.getvalue())


if __name__ == "__main__":
    unittest.main()
