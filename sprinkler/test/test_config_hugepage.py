import unittest
from unittest.mock import patch

from sprinkler.connect.targets import local_target
from sprinkler.execution import RunRequest, run_feature


def _result(stdout="", ok=True, rc=0, stderr=""):
    return {"ok": ok, "rc": rc, "stdout": stdout, "stderr": stderr,
            "error_type": "" if ok else "command"}


def _request(count=1024):
    return RunRequest(
        feature="config_hugepage", targets=(local_target("cpu_os"),),
        options={"hugepages_count": count})


class ConfigHugepageTest(unittest.TestCase):
    def test_already_configured_skips_write(self):
        with patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   return_value=[_result("2048\n")]) as run:
            result = run_feature(_request())
        self.assertTrue(result.ok)
        self.assertTrue(result.data["rows"][0]["skipped"])
        self.assertEqual(run.call_count, 1)

    def test_configure_then_verify(self):
        mem_before = "MemTotal: 1000 kB\nHugePages_Total: 0\n"
        mem_after = "MemTotal: 1000 kB\nHugePages_Total: 1024\n"
        with patch("sprinkler.auto.health.config_hugepage.execute_commands",
                   side_effect=[
                       [_result("0\n")],
                       [_result(mem_before), _result(), _result("1024\n"), _result(mem_after)],
                   ]) as run:
            result = run_feature(_request())
        self.assertTrue(result.ok)
        row = result.data["rows"][0]
        self.assertEqual((row["before"], row["after"]), (0, 1024))
        commands = run.call_args_list[1].args[1]
        self.assertIn("sudo -n", commands[1])


if __name__ == "__main__":
    unittest.main()
