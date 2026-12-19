import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.health.config_hugepage import (
    _request_from_args,
    config_hugepage_check,
    ensure_hugepages,
)
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature


def _result(stdout="", ok=True, rc=0, stderr=""):
    return {"ok": ok, "rc": rc, "stdout": stdout, "stderr": stderr,
            "error_type": "" if ok else "command"}


def _request(count=1024):
    return RunRequest(
        feature="config_hugepage", targets=(local_target("cpu_os"),),
        options={"hugepages_count": count})


class ConfigHugepageTest(unittest.TestCase):
    def test_no_target_is_local_and_env_count_is_an_option(self):
        args = get_args_parser().parse_args(["-cpu-hugepage"])
        with patch.dict(os.environ, {"HUGEPAGES_COUNT": "1024"}, clear=True):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["hugepages_count"], 1024)
        self.assertEqual(request.options["nr_hugepages_path"], "/proc/sys/vm/nr_hugepages")

    def test_already_configured_skips_write(self):
        with patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   return_value=[_result("2048\n")]) as run:
            result = run_feature(_request())
        self.assertTrue(result.ok)
        self.assertTrue(result.data["rows"][0]["skipped"])
        self.assertEqual(result.data["rows"][0]["before"], 2048)
        self.assertEqual(run.call_count, 1)
        self.assertIn("跳过配置", result.data["rows"][0]["messages"][0]["text"])

    def test_configure_then_verify(self):
        mem_before = "MemTotal: 1000 kB\nHugePages_Total: 0\n"
        mem_after = "MemTotal: 1000 kB\nHugePages_Total: 1024\n"
        with patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   return_value=[_result("0\n")]), \
             patch("sprinkler.auto.health.config_hugepage.execute_command_jobs",
                   return_value=[[_result(mem_before), _result(), _result("1024\n"),
                                  _result(mem_after)]]) as jobs_run:
            result = run_feature(_request())
        self.assertTrue(result.ok)
        row = result.data["rows"][0]
        self.assertEqual((row["before"], row["after"]), (0, 1024))
        self.assertFalse(row["skipped"])
        self.assertIn("验证通过", " ".join(m["text"] for m in row["messages"]))
        self.assertIn("HugePages_Total: 1024", " ".join(row["meminfo_after_lines"]))
        commands = jobs_run.call_args.args[1][0][1]
        self.assertEqual(len(commands), 4)
        self.assertIn("sudo -n", commands[1])
        self.assertIn("1024", commands[1])

    def test_failed_write_is_structured(self):
        with patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   return_value=[_result("0\n")]), \
             patch("sprinkler.auto.health.config_hugepage.execute_command_jobs",
                   return_value=[[_result("MemTotal: 1\n"),
                                  _result("", ok=False, rc=1, stderr="permission denied"),
                                  _result("0\n"), _result("MemTotal: 1\n")]]):
            result = run_feature(_request())
        self.assertFalse(result.ok)
        self.assertIn("permission denied", " ".join(result.errors))
        self.assertFalse(result.data["rows"][0]["ok"])

    def test_remote_write_phase_uses_shared_command_jobs(self):
        targets = (
            ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"}),
            ConnectionTarget(name="node-b", host="10.0.0.2", meta={"kind": "cpu_os"}),
        )
        request = RunRequest(
            feature="config_hugepage", targets=targets, parallel=2,
            options={"hugepages_count": 1024})
        mem_before = "MemTotal: 1000 kB\nHugePages_Total: 0\n"
        mem_after = "MemTotal: 1000 kB\nHugePages_Total: 1024\n"
        write_batch = [_result(mem_before), _result(), _result("1024\n"), _result(mem_after)]
        with patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   return_value=[_result("0\n"), _result("0\n")]), \
             patch("sprinkler.auto.health.config_hugepage.execute_command_jobs",
                   return_value=[write_batch, write_batch]) as jobs_run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.data["rows"]), 2)
        jobs = jobs_run.call_args.args[1]
        self.assertEqual([target.host for target, _commands in jobs],
                         ["10.0.0.1", "10.0.0.2"])

    def test_ensure_hugepages_uses_local_request(self):
        with patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   return_value=[_result("2048\n")]) as run:
            self.assertTrue(ensure_hugepages(_NullLog(), 1024))
        self.assertTrue(run.call_args.args[0].targets[0].is_local)

    def test_cli_prints_progress(self):
        args = get_args_parser().parse_args(["-cpu-hugepage"])
        mem = "MemTotal: 1000 kB\nHugePages_Total: 4096\n"
        with patch.dict(os.environ, {"HUGEPAGES_COUNT": "1024",
                                     "SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   return_value=[_result("0\n")]), \
             patch("sprinkler.auto.health.config_hugepage.execute_command_jobs",
                   return_value=[[_result(mem), _result(), _result("1024\n"), _result(mem)]]), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(config_hugepage_check(args), 0)
        self.assertIn("大页内存配置成功: 1024 页", output.getvalue())
        self.assertIn("验证通过", output.getvalue())


class _NullLog:
    def info(self, message):
        pass

    def ok(self, message):
        pass

    def fail(self, message):
        pass

    def write_target_results(self, target_name, results):
        pass


if __name__ == "__main__":
    unittest.main()
