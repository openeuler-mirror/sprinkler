"""Regression tests for request-level option and timeout plumbing."""

import io
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sprinkler.arguments import get_args_parser, parse_args
from sprinkler.auto.bandwidth.common import args_link_mode, udie_link_mode
from sprinkler.auto.bandwidth.core.runner import UrmaBandwidthRequest, _urma_settings
from sprinkler.auto.bandwidth.planning import remote_ping_check
from sprinkler.auto.bandwidth.topology.inventory import ClusterInventoryBuilder
from sprinkler.auto.base import cluster_nopass as cluster_nopass_module
from sprinkler.auto.base import no_pass as no_pass_module
from sprinkler.checker.serdes import pn as pn_module
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, RunResult, run_feature
from sprinkler.mcp.adapter import call_feature_tool, request_from_tool_arguments
from sprinkler.network import execute_npu as execute_npu_module
from sprinkler.test.test_remote_ping_check import make_host_pairs, make_topology


class ClusterNoPassRequestTest(unittest.TestCase):
    def test_request_target_port_reaches_nodes(self):
        target = ConnectionTarget(name="node-a", host="192.0.2.10", port=2222,
                                  user="tester", password="secret")
        request = RunRequest(feature="cluster_nopass", targets=(target,))
        args = cluster_nopass_module._args_from_request(request)
        nodes = cluster_nopass_module._resolve_targets(args)
        self.assertEqual(nodes[0].port, 2222)

    def test_open_ssh_uses_node_port_and_agent_keys(self):
        cred = cluster_nopass_module.NodeCred(
            host="192.0.2.10", user="tester", password="", port=2222)
        client = MagicMock()
        with patch.object(cluster_nopass_module.paramiko, "SSHClient",
                          return_value=client):
            cluster_nopass_module._open_ssh(cred)
        kwargs = client.connect.call_args.kwargs
        self.assertEqual(kwargs["port"], 2222)
        self.assertTrue(kwargs["allow_agent"])
        self.assertTrue(kwargs["look_for_keys"])

    def test_noninteractive_missing_password_does_not_block_key_auth(self):
        node = cluster_nopass_module.NodeCred(
            host="192.0.2.10", user="tester", password="")
        with patch.object(cluster_nopass_module, "is_noninteractive",
                          return_value=True), \
                patch.object(cluster_nopass_module, "_interactive_available",
                             return_value=False):
            self.assertTrue(cluster_nopass_module._fill_passwords([node], MagicMock()))

    def test_interactive_password_fill_skips_nodes_with_working_key_auth(self):
        node = cluster_nopass_module.NodeCred(
            host="192.0.2.10", user="tester", password="")
        with patch.object(cluster_nopass_module, "_interactive_available",
                          return_value=True), \
                patch.object(cluster_nopass_module, "_key_auth_works",
                             return_value=True), \
                patch.object(cluster_nopass_module.getpass, "getpass") as prompt:
            self.assertTrue(cluster_nopass_module._fill_passwords([node], MagicMock()))
        prompt.assert_not_called()

    def test_mcp_calls_run_noninteractive(self):
        seen = []

        def fake_run_feature(request):
            from sprinkler.utils.password_prompt import is_noninteractive
            seen.append(is_noninteractive())
            return RunResult(feature=request.feature, ok=True)

        with patch("sprinkler.mcp.adapter.run_feature", side_effect=fake_run_feature):
            payload = call_feature_tool("cpu_perf_query", {})
        self.assertTrue(payload["ok"])
        self.assertEqual(seen, [True])


class RemotePingOptionsTest(unittest.TestCase):
    def setUp(self):
        self.target = ConnectionTarget(name="node-a", host="10.0.0.1")
        self.topology = make_topology()
        self.host_pairs = make_host_pairs((4, 5, 6, 7))
        self.inventory = ClusterInventoryBuilder().from_topology(
            self.target, self.topology, self.host_pairs)

    def test_remote_d2d_pair_spec_is_honored(self):
        pairs = remote_ping_check.build_remote_ping_pairs(
            self.topology, self.host_pairs, self.inventory, self.target,
            [4, 5], ["d2d"], options={"pair_spec": "4-5"})
        self.assertEqual([(pair["client_rank"], pair["server_rank"]) for pair in pairs],
                         [(4, 5)])

    def test_request_settings_keep_every_pair_option(self):
        options = {
            "mode": "d2d", "rank": "4-5", "same_plane": True, "pair_spec": "4-5",
            "xboard_pair_spec": "4-5", "udie": 1, "d2d_mode": "alltoall",
            "d2d_main": 4, "server_rank": "4", "remote_plan": "/tmp/plan.json",
        }
        request = RunRequest(feature="ping_check", targets=(self.target,),
                             options=options)
        settings = remote_ping_check._settings_from_request(request, dict(options))
        for name in remote_ping_check.PAIR_REQUEST_OPTIONS:
            self.assertEqual(getattr(settings, name), options[name])

    def test_remote_handler_forwards_pair_options_into_planning(self):
        request = RunRequest(
            feature="ping_check", targets=(self.target,), parallel=1,
            options={"rank": "4-5", "mode": "d2d", "d2d_mode": "many-to-one",
                     "pair_spec": "4-5"})
        with patch.object(remote_ping_check, "collect_remote_ping_pairs",
                          return_value=[]) as collect, \
                patch.object(remote_ping_check, "PingCheckRunner") as runner_cls:
            runner_cls.return_value.run.return_value = []
            run_feature(request)
        settings = collect.call_args.args[0]
        self.assertEqual(settings.pair_spec, "4-5")


class ExecuteNpuTimeoutTest(unittest.TestCase):
    def _request(self, argv):
        with patch("sys.argv", ["sprinkler", *argv]):
            args = get_args_parser().parse_args(argv)
            return execute_npu_module._request_from_args(args)

    def test_cli_timeout_is_written_to_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cmds.txt"
            path.write_text("hostname\n", encoding="utf-8")
            request = self._request(["-execute-npu", str(path), "-timeout", "77"])
        self.assertEqual(request.timeout, 77)

    def test_mcp_timeout_is_written_to_request(self):
        request = request_from_tool_arguments(
            "execute_npu", {"options": {"command_file": "/tmp/cmds.txt"},
                            "timeout": 77})
        self.assertEqual(request.timeout, 77)

    def test_local_request_uses_unified_executor_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cmds.txt"
            path.write_text("hostname\n", encoding="utf-8")
            request = RunRequest(
                feature="execute_npu", targets=(local_target("cpu_os"),),
                options={"command_file": str(path)}, timeout=77)
            with patch.object(execute_npu_module, "_npu_aliases",
                              return_value=["npu0"]), \
                    patch.object(execute_npu_module, "execute_commands") as execute:
                execute.side_effect = [
                    [{"ok": True, "rc": 0, "stdout": "", "stderr": ""}],
                    [{"ok": True, "rc": 0, "stdout": "ok\n", "stderr": ""}],
                ]
                with redirect_stdout(io.StringIO()):
                    result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(execute.call_args_list[1].args[0].timeout, 77)
        self.assertIn("ssh ", execute.call_args_list[1].args[1][0][0])


class PnCheckTimeoutTest(unittest.TestCase):
    def test_runner_reads_request_timeout(self):
        runner = pn_module.PnCheckRunner(SimpleNamespace(
            rank="0", udie=0, port_mode="x2", pn_ports="0", parallel=1, timeout=77))
        self.assertEqual(runner.timeout, 77)

    def test_local_request_uses_same_fetch_path_and_timeout(self):
        request = RunRequest(
            feature="pn_check", targets=(local_target("cpu_os"),),
            options={"rank": "0", "udie": 0, "port_mode": "x2", "pn_ports": "0"},
            timeout=77)
        items = [{"rank": 0, "target": "NPU0", "execute_eid": "eid"}]
        row = {"npu": 0, "port": 0, "dir": "tx", "ok": True, "target": "127.0.0.1:NPU0"}
        with patch.object(pn_module, "build_local_npu_items", return_value=items), \
                patch.object(pn_module, "ensure_tools"), \
                patch.object(pn_module, "_fetch_pn_outcomes", return_value={}) as fetch, \
                patch.object(pn_module.PnCheckRunner, "run", return_value=[row]), \
                patch.object(pn_module, "render_matrix", return_value=[]):
            result = pn_module._run_request(request, run_log=MagicMock())
        self.assertTrue(result.ok)
        self.assertEqual(fetch.call_args.args[0].timeout, 77)
        self.assertEqual(result.data["rows"], [row])

    def test_remote_fetch_uses_request_timeout(self):
        target = ConnectionTarget(name="node-a", host="192.0.2.10",
                                  meta={"kind": "cpu_os"})
        request = RunRequest(
            feature="pn_check", targets=(target,),
            options={"rank": "0", "udie": 0, "port_mode": "x2", "pn_ports": "0"},
            timeout=77)
        runner = pn_module.PnCheckRunner(SimpleNamespace(
            rank="0", udie=0, port_mode="x2", pn_ports="0", parallel=1, timeout=77))
        items = [{"rank": 0, "target": "npu0", "execute_eid": "eid"}]
        with patch.object(pn_module, "execute_commands", return_value=[]) as execute:
            pn_module._fetch_pn_outcomes(
                request, target, runner, items, MagicMock())
        self.assertEqual(execute.call_args.args[0].timeout, 77)


class NoPassAskpassCleanupTest(unittest.TestCase):
    def test_askpass_is_removed_when_execution_phase_raises(self):
        target = ConnectionTarget(name="node-a", host="192.0.2.10",
                                  user="root", password="pw")
        request = RunRequest(feature="no_pass", targets=(target,),
                             options={"jobs": 1})
        node = MagicMock(home="/home/root")
        node.run.return_value = (0, "", "")
        node.read_text.return_value = "ssh-ed25519 AAAA"
        with patch.object(no_pass_module, "_node_pairs",
                          return_value={0: ["192.0.2.1", "192.0.2.2"]}), \
                patch.object(no_pass_module, "run_parallel",
                             side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                no_pass_module._configure_no_pass_node(request, target, node, "pw", "rootpw")
        node.remove.assert_any_call(
            f"/tmp/sprinkler_nopass_askpass_{os.getpid()}.sh")

    def test_local_console_matches_master_format_and_order(self):
        node = MagicMock(home="/home/root")
        node.run.return_value = (0, "", "")
        node.read_text.return_value = "ssh-ed25519 AAAA"
        request = RunRequest(
            feature="no_pass", targets=(local_target("cpu_os"),),
            options={"jobs": 2})
        with tempfile.TemporaryDirectory() as tmp:
            output = io.StringIO()
            with patch.object(no_pass_module, "default_log_root",
                              return_value=Path(tmp)), \
                    patch.object(no_pass_module, "_node_pairs",
                                 return_value={0: ["s0", "d0"], 1: ["s1", "d1"]}), \
                    redirect_stdout(output):
                reporter = no_pass_module._NoPassReporter()
                ok, errors = no_pass_module._configure_no_pass_node(
                    request, request.targets[0], node, "pw", "rootpw",
                    reporter=reporter)
            self.assertTrue(ok, errors)
            lines = [re.sub(r"\x1b\[[0-9;]*m", "", line)
                     for line in output.getvalue().splitlines()]
            self.assertEqual(len(lines), 6)
            self.assertTrue(all(
                re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d - ", line)
                for line in lines))
            self.assertIn("开始配置: 2 对", lines[0])
            self.assertIn("并发数: 2", lines[1])
            self.assertIn("[1/2] npu0 s0 -> d0  已配置", lines[2])
            self.assertIn("[2/2] npu1 s1 -> d1  已配置", lines[3])
            self.assertIn("汇总: 总2 SSH成功2 SSH失败0 Ping失败0", lines[4])
            self.assertIn("完整日志:", lines[5])
            self.assertTrue(reporter.results_file.exists())
            self.assertIn("开始配置: 2 对",
                          reporter.results_file.read_text(encoding="utf-8"))


class UdUnificationTest(unittest.TestCase):
    def test_udie_maps_to_link_mode(self):
        self.assertEqual(udie_link_mode(None), "all")
        self.assertEqual(udie_link_mode(0), "u0")
        self.assertEqual(udie_link_mode(1), "u1")
        self.assertEqual(args_link_mode(SimpleNamespace(mode="xd2d")), "all")
        self.assertEqual(args_link_mode(SimpleNamespace(mode="xd2d", udie=0)), "u0")
        self.assertEqual(args_link_mode(SimpleNamespace(mode="ubg")), "ubg")
        with self.assertRaisesRegex(ValueError, "-udie"):
            args_link_mode(SimpleNamespace(mode="ubg", udie=1))

    def test_removed_link_mode_prints_udie_hint(self):
        error_output = io.StringIO()
        with redirect_stderr(error_output):
            with self.assertRaises(SystemExit) as ctx:
                parse_args(["-link-mode", "u1"])
        self.assertEqual(ctx.exception.code, 2)
        message = error_output.getvalue()
        self.assertIn("-link-mode 已移除", message)
        self.assertIn("-udie 1", message)

    def test_mcp_rejects_link_mode_with_hint_and_accepts_udie(self):
        with self.assertRaisesRegex(ValueError, "options.udie"):
            request_from_tool_arguments("ping_check", {"options": {"link_mode": "u1"}})
        request = request_from_tool_arguments(
            "ping_check", {"options": {"udie": 1, "mode": "xd2d"}})
        self.assertEqual(request.options["udie"], 1)


class SinglePortModeAutoTest(unittest.TestCase):
    def test_machine_type_auto_selects_mode(self):
        for machine_type, expected in (("a5_server", "xd2d"), ("a6_server", "d2d")):
            args = SimpleNamespace(mode="all", machine_type=machine_type,
                                   urma_bandwidth=None, rank=None, _mode_explicit=False)
            UrmaBandwidthRequest(args).apply()
            self.assertEqual(args.mode, expected)
            self.assertEqual(args.bandwidth_modes, [expected])
            request = RunRequest(
                feature="urma_bandwidth", targets=(local_target("cpu_os"),),
                options={"machine_type": machine_type})
            settings = _urma_settings(request)
            self.assertEqual(settings.mode, expected)
            self.assertFalse(settings._mode_explicit)

    def test_explicit_mode_is_preserved(self):
        request = RunRequest(
            feature="urma_bandwidth", targets=(local_target("cpu_os"),),
            options={"machine_type": "a5_server", "mode": "all"})
        settings = _urma_settings(request)
        self.assertEqual(settings.mode, "all")
        self.assertTrue(settings._mode_explicit)


if __name__ == "__main__":
    unittest.main()
