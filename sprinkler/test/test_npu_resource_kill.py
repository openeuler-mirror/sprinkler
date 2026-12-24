import unittest
from unittest.mock import patch

from sprinkler.connect.targets import local_target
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
    def test_query_then_kill_uses_the_request_then_returns_structured_rows(self):
        request = RunRequest(
            feature="npu_resource_kill", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   side_effect=[[_query_result()], [_kill_result(), _kill_result()]]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["killed_count"], 2)
        self.assertEqual(run.call_args_list[1].args[1],
                         [["kill -9 123", "kill -9 456"]])

    def test_no_processes_does_not_send_kill_commands(self):
        request = RunRequest(
            feature="npu_resource_kill", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   return_value=[_query_result("Process id  Process name\n")]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["killed_count"], 0)
        self.assertEqual(run.call_count, 1)

    def test_kill_failure_marks_result_failed(self):
        request = RunRequest(
            feature="npu_resource_kill", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.health.npu_resource_kill.execute_commands",
                   side_effect=[[_query_result()],
                                [_kill_result(), _kill_result(False)]]):
            result = run_feature(request)
        row = result.data["rows"][0]
        self.assertFalse(result.ok)
        self.assertFalse(row["ok"])
        self.assertEqual(len(row["failed"]), 1)
        self.assertTrue(any("终止失败" in error for error in result.errors))


if __name__ == "__main__":
    unittest.main()
