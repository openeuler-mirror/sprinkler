import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.health.npu_resource_kill import (
    _request_from_args,
    npu_resource_kill,
    parse_npu_processes,
)
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature

NPU_SMI_OUTPUT = "\n".join([
    "Process id    Process name",
    "| 0 | 123 | python |",
    "| 1 | 456 | python |",
    "| 0 | 123 | python |",
]) + "\n"


def _query_result(stdout=NPU_SMI_OUTPUT, ok=True, rc=0, stderr=""):
    return {"ok": ok, "rc": rc, "stdout": stdout, "stderr": stderr,
            "error_type": "" if ok else "command"}


def _kill_result(ok=True):
    return {"ok": ok, "rc": 0 if ok else 1, "stdout": "",
            "stderr": "" if ok else "no such process", "error_type": "" if ok else "command"}


class NpuResourceKillTest(unittest.TestCase):
    def test_parse_npu_processes_keeps_duplicate_lines_for_deduplication(self):
        processes = parse_npu_processes(NPU_SMI_OUTPUT)
        self.assertEqual([(p["npu_id"], p["pid"], p["name"]) for p in processes],
                         [("0", "123", "python"), ("1", "456", "python"),
                          ("0", "123", "python")])

    def test_no_target_is_local(self):
        args = get_args_parser().parse_args(["-npu-kill"])
        with patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.feature, "npu_resource_kill")

    def test_query_then_kill_uses_the_request_then_returns_structured_rows(self):
        request = RunRequest(
            feature="npu_resource_kill", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   return_value=[_query_result()]) as run, \
             patch("sprinkler.auto.health.npu_resource_kill.execute_command_jobs",
                   return_value=[[_kill_result(), _kill_result()]]) as jobs_run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["found_count"], 2)
        self.assertEqual(result.data["killed_count"], 2)
        self.assertEqual(result.data["rows"][0]["groups"][0]["count"], 2)
        self.assertEqual(run.call_args_list[0].args[1], ["npu-smi info"])
        self.assertEqual(jobs_run.call_args.args[1][0][1],
                         ["kill -9 123", "kill -9 456"])
        self.assertEqual(jobs_run.call_args.args[1][0][0], request.targets[0])

    def test_no_processes_does_not_send_kill_commands(self):
        request = RunRequest(
            feature="npu_resource_kill", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   return_value=[_query_result("Process id  Process name\n")]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["killed_count"], 0)
        self.assertEqual(run.call_count, 1)

    def test_remote_kill_phase_uses_shared_command_jobs(self):
        targets = (
            ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"}),
            ConnectionTarget(name="node-b", host="10.0.0.2", meta={"kind": "cpu_os"}),
        )
        request = RunRequest(feature="npu_resource_kill", targets=targets, parallel=2)
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   return_value=[_query_result(), _query_result()]), \
             patch("sprinkler.auto.health.npu_resource_kill.execute_command_jobs",
                   return_value=[[_kill_result(), _kill_result()],
                                 [_kill_result(), _kill_result()]]) as jobs_run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["killed_count"], 4)
        self.assertEqual(
            [target.host for target, _commands in jobs_run.call_args.args[1]],
            ["10.0.0.1", "10.0.0.2"])

    def test_query_failure_is_structured(self):
        request = RunRequest(
            feature="npu_resource_kill", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   return_value=[_query_result("", ok=False, rc=127, stderr="npu-smi missing")]):
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertIn("npu-smi missing", result.errors[0])
        self.assertFalse(result.data["rows"][0]["ok"])

    def test_cli_prints_killed_processes(self):
        args = get_args_parser().parse_args(["-npu-kill"])
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   return_value=[_query_result()]), \
             patch("sprinkler.auto.health.npu_resource_kill.execute_command_jobs",
                   return_value=[[_kill_result(), _kill_result()]]), \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(npu_resource_kill(args), 0)
        self.assertIn("已终止 PID 123 (NPU 0)", output.getvalue())
        self.assertIn("共终止 2 个进程", output.getvalue())


if __name__ == "__main__":
    unittest.main()
