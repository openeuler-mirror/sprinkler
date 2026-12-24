"""Tests for unified single-node PTA test (local/remote/MCP)."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.oneclick import pta_test as pta
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature
from sprinkler.mcp.adapter import call_feature_tool, request_from_tool_arguments, tool_definitions
from sprinkler.mcp.schemas import FEATURE_DESCRIPTIONS, FEATURE_GROUPS, OPTION_SCHEMAS


def _marker_output(nproc=2, addr="192.0.2.10", cann_active=1, rc=0, output=""):
    lines = [
        f"{pta.NPROC_MARK} {nproc}",
        f"{pta.MASTER_ADDR_MARK} {addr}",
        f"{pta.CANN_ACTIVE_MARK} {cann_active}",
        pta.OUTPUT_BEGIN_MARK,
    ]
    if output:
        lines.append(output)
    lines.append(f"{pta.OUTPUT_END_MARK} {rc}")
    return "\n".join(lines) + "\n"


def _result(stdout="", rc=0, ok=None, error_type="", stderr="", target="node"):
    return {
        "target": target, "host": "192.0.2.1", "port": 22, "user": "root",
        "backend": "local", "cmd": "bash -c secret-script", "ok": (rc == 0 if ok is None else ok),
        "rc": rc, "error_type": error_type, "stdout": stdout, "stderr": stderr, "elapsed": 0.1,
    }


GPT_OUTPUT = (
    "Device: 0, 总耗时: 8.1234, 传输耗时: 0.2345, 计算耗时: 7.8000, "
    "核心频率: 1650, 当前频率: 1620, 温度: 62, 功率: 198.5\n"
    "Device: 1, 总耗时: 8.2345, 传输耗时: 0.2456, 计算耗时: 7.9000, "
    "核心频率: 1650, 当前频率: 1640, 温度: 64, 功率: 205.3\n"
)


def _request(argv):
    args = get_args_parser().parse_args(argv)
    with patch("sys.argv", ["sprinkler", *argv]), patch.dict(os.environ, {}, clear=True):
        return pta._request_from_args(args)


class PtaRequestTest(unittest.TestCase):
    def test_default_is_local_single_machine(self):
        request = _request(["-pta-test"])
        self.assertEqual(request.feature, "pta_test")
        self.assertEqual(request.options, {})
        self.assertEqual(request.timeout, 60)
        self.assertEqual(len(request.targets), 1)
        self.assertTrue(request.targets[0].is_local)

    def test_cli_and_mcp_produce_equivalent_requests(self):
        argv = ["-pta-test", "-op-type", "gpt", "-rank", "0,1", "-master-port", "29500",
                "-conda-env", "torch_npu", "-cann-path", "/opt/cann/set_env.sh",
                "-ip", "192.0.2.1", "-user", "tester", "-pwd", "secret",
                "-parallel", "4", "-timeout", "88"]
        cli_request = _request(argv)
        options = {"op_type": "gpt", "rank": "0,1", "master_port": 29500,
                   "conda_env": "torch_npu", "cann_path": "/opt/cann/set_env.sh"}
        mcp_request = request_from_tool_arguments("pta_test", {
            "targets": [{"host": "192.0.2.1", "user": "tester", "password": "secret"}],
            "options": options, "parallel": 4, "timeout": 88,
        })
        self.assertEqual(cli_request.options, options)

        def comparable(request):
            return (
                request.feature, request.options, request.parallel, request.timeout,
                request.connect_timeout, request.connection_type,
                tuple((t.host, t.port, t.user, t.password) for t in request.targets),
            )

        self.assertEqual(comparable(cli_request), comparable(mcp_request))

    def test_invalid_inputs_are_rejected_before_execution(self):
        for options in ({"op_type": "bad"}, {"master_port": 0}, {"nproc_per_node": -1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                request_from_tool_arguments("pta_test", {"options": options})
        with patch("sprinkler.mcp.adapter.run_feature") as run:
            payload = call_feature_tool("pta_test", {"options": {"op_type": "bogus"}})
        self.assertFalse(payload["ok"])
        run.assert_not_called()

        for options in ({"rank": "0,x"}, {"cann_path": ""}):
            request = RunRequest(feature="pta_test", targets=(local_target("cpu_os"),),
                                 options=options)
            with patch.object(pta, "execute_commands") as execute:
                self.assertFalse(run_feature(request).ok)
            execute.assert_not_called()

        bad_kind = request_from_tool_arguments("pta_test", {
            "targets": [{"host": "192.0.2.1", "kind": "cpu_bmc"}]})
        with patch.object(pta, "execute_commands") as execute:
            result = run_feature(bad_kind)
        self.assertFalse(result.ok)
        self.assertIn("cpu_os", result.errors[0])
        execute.assert_not_called()

        with patch("sys.argv", ["sprinkler", "-pta-test", "-xlsx", "/missing.xlsx"]), \
                patch.dict(os.environ, {}, clear=True):
            args = get_args_parser().parse_args(["-pta-test", "-xlsx", "/missing.xlsx"])
            with self.assertRaises(FileNotFoundError):
                pta._request_from_args(args)


class PtaHandlerTest(unittest.TestCase):
    def test_local_gpt_success_and_rank_overrides_nproc(self):
        request = RunRequest(
            feature="pta_test", targets=(local_target("cpu_os"),),
            options={"op_type": "gpt", "rank": "0-1", "nproc_per_node": 8,
                     "cann_path": "/opt/cann/set_env.sh"},
            timeout=90,
        )
        output = _marker_output(nproc=2, output=GPT_OUTPUT)
        with patch.object(pta, "execute_commands", return_value=[_result(output)]) as execute:
            result = run_feature(request)
        self.assertTrue(result.ok)
        node = result.data["nodes"][0]
        self.assertEqual(node["nproc"], 2)
        self.assertEqual(node["master_addr"], "192.0.2.10")
        self.assertTrue(node["cann_active"])
        self.assertEqual([row["device"] for row in node["gpt_results"]], [0, 1])
        self.assertEqual(node["gpt_results"][0]["step_time"], "8.1234")
        self.assertEqual(node["rank_list"], "0,1")
        self.assertNotIn("cmd", result.targets[0])
        command = execute.call_args.args[1][0]
        self.assertEqual(execute.call_args.args[0].timeout, 90)
        self.assertIn("NPROC=2", command)
        self.assertIn("--rank 0,1", command)

        alltoall = RunRequest(
            feature="pta_test", targets=(local_target("cpu_os"),),
            options={"op_type": "alltoall", "rank": "2-3"},
        )
        tensor_output = _marker_output(nproc=2, output="tensor([0., 1.], device='npu:2')")
        with patch.object(pta, "execute_commands", return_value=[_result(tensor_output)]) as execute:
            self.assertTrue(run_feature(alltoall).ok)
        alltoall_command = execute.call_args.args[1][0]
        self.assertIn("NPROC=2", alltoall_command)
        self.assertIn("--rank 2,3", alltoall_command)

    def test_remote_partial_failure_and_validation_failure(self):
        targets = (
            ConnectionTarget(name="node-a", host="192.0.2.1", meta={"kind": "cpu_os"}),
            ConnectionTarget(name="node-b", host="192.0.2.2", meta={"kind": "cpu_os"}),
        )
        request = RunRequest(
            feature="pta_test", targets=targets,
            options={"op_type": "alltoall", "nproc_per_node": 2}, timeout=30,
        )
        good = _marker_output(nproc=2, output="tensor([0., 1.], device='npu:0')")
        bad = _marker_output(nproc=2, rc=1, output="error: rank init failed")
        with patch.object(pta, "execute_commands", return_value=[_result(good), _result(bad, rc=1)]):
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["passed"], 1)
        self.assertTrue(result.data["nodes"][0]["ok"])
        self.assertIn("退出码: 1", result.data["nodes"][1]["reason"])
        self.assertTrue(any("node-b" in error for error in result.errors))

        mismatch = _marker_output(nproc=2, output="Hccl: tensor([1.])")
        mismatch_request = RunRequest(
            feature="pta_test", targets=(targets[0],),
            options={"op_type": "allreduce", "nproc_per_node": 2},
        )
        with patch.object(pta, "execute_commands", return_value=[_result(mismatch)]):
            failed = run_feature(mismatch_request)
        self.assertFalse(failed.ok)
        self.assertIn("验证失败", failed.data["nodes"][0]["reason"])

    def test_runtime_error_cases_are_reported(self):
        local = (local_target("cpu_os"),)
        request = RunRequest(feature="pta_test", targets=local,
                             options={"cann_path": "/no/such/set_env.sh"})
        error_output = (f"{pta.CANN_ACTIVE_MARK} 0\n"
                        f"{pta.ERROR_MARK} CANN set_env 文件不存在: /no/such/set_env.sh\n")
        with patch.object(pta, "execute_commands",
                          return_value=[_result(error_output, rc=2, ok=False)]):
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertIn("CANN set_env 文件不存在", result.data["nodes"][0]["reason"])

        timeout_result = _result("", rc=255, ok=False, error_type="timeout",
                                 stderr="command timed out after 30s")
        with patch.object(pta, "execute_commands", return_value=[timeout_result]):
            timed_out = run_feature(RunRequest(feature="pta_test", targets=local, timeout=30))
        self.assertEqual(timed_out.data["nodes"][0]["reason"], "测试超时 (30s)")

        port_busy = _result(_marker_output(rc=1, output="bind failed: Address already in use"), rc=1)
        with patch.object(pta, "execute_commands", return_value=[port_busy]):
            busy = run_feature(RunRequest(
                feature="pta_test", targets=local, options={"master_port": 29999}))
        self.assertIn("master_port 29999 已被占用", busy.data["nodes"][0]["reason"])

        detail_fail = _result(_marker_output(rc=1, output="line one\n[ERROR] last detail"), rc=1)
        with patch.object(pta, "execute_commands", return_value=[detail_fail]):
            failed_detail = run_feature(RunRequest(feature="pta_test", targets=local))
        self.assertIn("[ERROR] last detail", failed_detail.data["nodes"][0]["reason"])

        with patch.object(pta, "execute_commands", side_effect=RuntimeError("连接失败")):
            failed = run_feature(RunRequest(feature="pta_test", targets=local))
        self.assertFalse(failed.ok)
        self.assertIn("连接失败", failed.errors[0])


class PtaCliAndMcpTest(unittest.TestCase):
    def test_cli_success_and_failure_exit_codes(self):
        argv = ["-pta-test", "-op-type", "gpt", "-nproc-per-node", "2"]
        args = get_args_parser().parse_args(argv)
        with tempfile.TemporaryDirectory() as tmp, \
                patch("sys.argv", ["sprinkler", *argv]), patch.dict(os.environ, {}, clear=True), \
                patch.object(pta, "execute_commands",
                             return_value=[_result(_marker_output(nproc=2, output=GPT_OUTPUT))]), \
                redirect_stdout(io.StringIO()) as output:
            args.log_root = tmp
            self.assertEqual(pta.execute(args), 0)
        self.assertIn("GPT测试结果 (按设备ID排序)", output.getvalue())
        self.assertIn("8.1234", output.getvalue())

        args = get_args_parser().parse_args(["-pta-test"])
        with tempfile.TemporaryDirectory() as tmp, \
                patch("sys.argv", ["sprinkler", "-pta-test"]), patch.dict(os.environ, {}, clear=True), \
                patch.object(pta, "execute_commands",
                             return_value=[_result(_marker_output(rc=1), rc=1)]), \
                redirect_stdout(io.StringIO()) as output:
            args.log_root = tmp
            self.assertEqual(pta.execute(args), 1)
        self.assertIn("测试失败", output.getvalue())

    def test_mcp_tool_is_exposed_and_executes_local_and_remote(self):
        definitions = {item["name"]: item for item in tool_definitions()}
        self.assertIn("pta_test", definitions)
        self.assertIn("pta_test", FEATURE_DESCRIPTIONS)
        self.assertEqual(sum("pta_test" in group for group in FEATURE_GROUPS.values()), 1)
        option_names = set(definitions["pta_test"]["inputSchema"]["properties"]["options"]["properties"])
        self.assertEqual(option_names, set(pta.OPTION_NAMES))
        for option in pta.OPTION_NAMES:
            self.assertIn(option, OPTION_SCHEMAS)

        local_output = _marker_output(nproc=2, output=GPT_OUTPUT)
        with patch.object(pta, "execute_commands", return_value=[_result(local_output)]):
            payload = call_feature_tool("pta_test", {"options": {"op_type": "gpt",
                                                                 "nproc_per_node": 2}})
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["nodes"][0]["gpt_results"][0]["device"], 0)
        self.assertNotIn("secret-script", str(payload))

        remote_output = _marker_output(nproc=2, output="tensor([0., 1.], device='npu:0')")
        remote_results = [
            _result(remote_output, target="node-a"),
            _result(remote_output, target="node-b"),
        ]
        with patch.object(pta, "execute_commands", return_value=remote_results) as execute:
            payload = call_feature_tool("pta_test", {
                "targets": [{"host": "192.0.2.1"}, {"host": "192.0.2.2"}],
                "options": {"op_type": "alltoall", "nproc_per_node": 2},
            })
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["data"]["nodes"]), 2)
        self.assertEqual([t.host for t in execute.call_args.args[0].targets],
                         ["192.0.2.1", "192.0.2.2"])


if __name__ == "__main__":
    unittest.main()
