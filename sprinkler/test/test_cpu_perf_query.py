import unittest
import io
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.base.cpu_perf_query import COMMANDS, _parse, _remote_node, _table, execute


LSHW = """  *-cpu:0
       version: Kunpeng 950 7592C
       slot: CPU0
       size: 2299MHz
       capacity: 2300MHz
  *-cpu:1
       version: Kunpeng 950 7592C
       slot: CPU1
       size: 2299MHz
       capacity: 2300MHz
"""
CPUPOWER = '''current policy: frequency should be within 1.20 GHz and 2.30 GHz.
                  The governor "performance" may decide which speed to use
  current CPU frequency: 2.30 GHz (asserted by call to hardware)
'''


def results(governors="cpu0=performance\ncpu1=performance\n", cpupower=CPUPOWER):
    return [{"rc": 0, "stdout": LSHW}, {"rc": 0, "stdout": cpupower},
            {"rc": 0, "stdout": governors}]


class CpuPerfQueryTest(unittest.TestCase):
    def test_example_reports_enabled_without_exact_frequency_match(self):
        args = get_args_parser().parse_args(["-cpu-perf-query", "-ip", "192.0.2.1"])
        self.assertTrue(args.cpu_perf_query)
        row = _parse("node", results())
        self.assertEqual(row["status"], "已开启")
        self.assertEqual(len(row["cpu_details"]), 2)
        self.assertIn("2299MHz/2300MHz", row["cpu"])
        self.assertIn("performance:2", row["governors"])
        table = _table(row)
        self.assertIn("检查维度", table)
        self.assertIn("CPU 硬件频率", table)
        self.assertIn("低于标称频率 1 MHz", table)
        self.assertEqual([check["result"] for check in row["checks"]], ["参考", "通过", "通过"])

    def test_non_performance_cpu_and_policy(self):
        row = _parse("node", results("cpu0=performance\ncpu1=powersave\n"))
        self.assertEqual(row["status"], "未开启")
        self.assertEqual(row["checks"][2]["result"], "异常")
        self.assertIn("cpu1：powersave", _table(row))
        self.assertEqual(_parse("node", results(cpupower=CPUPOWER.replace('"performance"', '"powersave"')))["status"], "未开启")

    def test_failure_and_missing_data_are_indeterminate(self):
        failed = results()
        failed[0] = {"rc": 1, "stderr": "lshw missing"}
        row = _parse("node", failed)
        self.assertEqual(row["status"], "已开启")
        self.assertEqual(row["checks"][0]["result"], "采集失败")
        self.assertEqual(_parse("node", results("cpu0=performance\ncpu1=unavailable\n"))["status"], "无法判断")
        self.assertEqual(_parse("node", results("cpu0=performance\nbad record\n"))["status"], "无法判断")
        self.assertEqual(_parse("node", results(cpupower=""))["status"], "无法判断")

    def test_reference_data_does_not_block_policy(self):
        missing_capacity = results()
        missing_capacity[0] = {"rc": 0, "stdout": LSHW.replace("capacity:", "missing:")}
        row = _parse("node", missing_capacity)
        self.assertEqual(row["status"], "已开启")
        self.assertEqual(row["checks"][0]["result"], "采集失败")

        row = _parse("node", results(cpupower=CPUPOWER.replace(
            "2.30 GHz (asserted by call to hardware)", "Unable to call hardware")))
        self.assertEqual(row["status"], "已开启")
        self.assertEqual(row["checks"][1]["result"], "通过")
        self.assertEqual(row["current_frequency"], "不可用")

    def test_table_wraps_without_losing_long_details(self):
        row = _parse("node", results("".join(f"cpu{i}=powersave\n" for i in range(50))))
        table = _table(row)
        self.assertIn("cpu0：powersave", table)
        self.assertIn("cpu49：powersave", table)
        from sprinkler.auto.base.cpu_perf_query import _width
        self.assertEqual(len({_width(line) for line in table.splitlines()}), 1)

    def test_color_only_on_terminal_and_plain_files(self):
        row = _parse("node", results("cpu0=performance\ncpu1=powersave\n"))
        plain = _table(row)
        colored = _table(row, use_color=True)
        self.assertIn("\033[32m通过\033[0m", colored)
        self.assertIn("\033[31m异常\033[0m", colored)
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", colored), plain)

        with tempfile.TemporaryDirectory() as directory, \
             patch.dict("os.environ", {}, clear=True), \
             patch("sprinkler.auto.base.cpu_perf_query._local", side_effect=results("cpu0=performance\ncpu1=powersave\n")), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            output.isatty = lambda: True
            self.assertEqual(execute(SimpleNamespace(log_root=directory)), 1)
            self.assertIn("\033[31m异常\033[0m", output.getvalue())
            log = next(Path(directory).rglob("run.log")).read_text(encoding="utf-8")
            self.assertNotIn("\033[", log)
            self.assertIn("异常", log)

    def test_remote_nodes_and_failure_exit(self):
        args = SimpleNamespace(ip="192.0.2.1,192.0.2.2", log_root=None)
        targets = [SimpleNamespace(name="node1"), SimpleNamespace(name="node2")]
        def run(targets, commands):
            self.assertEqual(commands, list(COMMANDS))
            return results()
        with patch.dict("os.environ", {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sprinkler.auto.base.cpu_perf_query.TargetContext") as context, \
             patch("sprinkler.auto.base.cpu_perf_query.create_runner") as create:
            context.return_value.get_targets.return_value = targets
            create.return_value.run.side_effect = run
            self.assertEqual(execute(args), 0)
            self.assertEqual(create.return_value.run.call_count, 2)
            create.return_value.run.side_effect = RuntimeError("连接失败")
            self.assertEqual(execute(args), 1)

    def test_remote_missing_results_are_reported(self):
        from unittest.mock import Mock
        runner = Mock()
        runner.run.return_value = results()[:1]
        row = _remote_node(runner, SimpleNamespace(name="node1"))
        self.assertEqual(row["status"], "无法判断")
        self.assertEqual([check["result"] for check in row["checks"]],
                         ["参考", "采集失败", "采集失败"])
        self.assertIn("无远程执行结果", row["detail"])

    def test_credentials_without_ip_are_not_treated_as_local(self):
        for option in ("-pwd", "-user"):
            value = "secret" if option == "-pwd" else "root,admin"
            args = get_args_parser().parse_args(["-cpu-perf-query", option, value])
            with self.subTest(option=option), \
                 patch.dict("os.environ", {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
                 patch("sprinkler.auto.base.cpu_perf_query._local") as local, \
                 patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(execute(args), 1)
                local.assert_not_called()
                self.assertIn("requires -ip" if option == "-pwd" else "require -ip", output.getvalue())


if __name__ == "__main__":
    unittest.main()
