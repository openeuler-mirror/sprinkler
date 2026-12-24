"""Regression tests for request-level option and timeout plumbing."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.planning import remote_ping_check
from sprinkler.auto.bandwidth.topology.inventory import ClusterInventoryBuilder
from sprinkler.auto.base import cluster_nopass as cluster_nopass_module
from sprinkler.auto.base import no_pass as no_pass_module
from sprinkler.checker.serdes import pn as pn_module
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, RunResult, run_feature
from sprinkler.mcp_adapter import call_feature_tool, request_from_tool_arguments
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

        with patch("sprinkler.mcp_adapter.run_feature", side_effect=fake_run_feature):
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
            "xboard_pair_spec": "4-5", "link_mode": "u1", "d2d_mode": "alltoall",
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

    def test_local_handler_forwards_request_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cmds.txt"
            path.write_text("hostname\n", encoding="utf-8")
            request = RunRequest(
                feature="execute_npu", targets=(local_target("cpu_os"),),
                options={"command_file": str(path)}, timeout=77)
            with patch.object(execute_npu_module, "execute_npu",
                              return_value=0) as execute:
                result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(execute.call_args.kwargs.get("timeout"), 77)

    def test_local_execute_applies_request_timeout_to_ssh_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cmds.txt"
            path.write_text("hostname\n", encoding="utf-8")
            args = SimpleNamespace(execute_npu=str(path), rank="0")
            with patch.object(execute_npu_module, "_npu_aliases",
                              return_value=["npu0"]), \
                    patch.object(execute_npu_module, "_probe_npu",
                                 return_value=("npu0", True, "")), \
                    patch.object(execute_npu_module, "_ssh_run",
                                 return_value=(0, "ok", "", False)) as ssh_run, \
                    patch.object(execute_npu_module, "_write_logs"), \
                    patch.object(execute_npu_module, "_print_summary"), \
                    redirect_stdout(io.StringIO()):
                rc = execute_npu_module.execute_npu(args, timeout=77)
        self.assertEqual(rc, 0)
        self.assertEqual(ssh_run.call_args.args[2], 77)


class PnCheckTimeoutTest(unittest.TestCase):
    def test_runner_reads_request_timeout(self):
        runner = pn_module.PnCheckRunner(SimpleNamespace(
            rank="0", udie=0, port_mode="x2", pn_ports="0", parallel=1, timeout=77))
        self.assertEqual(runner.timeout, 77)

    def test_local_handler_forwards_request_timeout(self):
        request = RunRequest(
            feature="pn_check", targets=(local_target("cpu_os"),),
            options={"rank": "0", "udie": 0, "port_mode": "x2", "pn_ports": "0"},
            timeout=77)
        with patch.object(pn_module, "pn_check_execute", return_value=0) as execute:
            result = pn_module._run_request(request)
        self.assertTrue(result.ok)
        self.assertEqual(execute.call_args.args[0].timeout, 77)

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
            pn_module._fetch_remote_pn_outcomes(
                request, target, runner, items, MagicMock())
        self.assertEqual(execute.call_args.args[0].timeout, 77)


class NoPassAskpassCleanupTest(unittest.TestCase):
    def test_askpass_is_removed_when_execution_phase_raises(self):
        target = ConnectionTarget(name="node-a", host="192.0.2.10",
                                  user="root", password="pw")
        request = RunRequest(feature="no_pass", targets=(target,),
                             options={"jobs": 1})
        sftp = MagicMock()
        sftp.normalize.return_value = "/home/root"
        client = MagicMock()
        client.open_sftp.return_value = sftp
        connector = MagicMock()
        connector.connect_client.return_value = client
        snapshot = SimpleNamespace(
            inventory={"ranks": [{"rank": 0, "device_id": 0}]},
            host_device_pairs={0: ["192.0.2.1", "192.0.2.2"]},
        )
        with patch("sprinkler.connect.ssh.os.SSHOSConnector",
                   return_value=connector), \
                patch("sprinkler.auto.bandwidth.planning.eid_pairs."
                      "collect_target_snapshot", return_value=snapshot), \
                patch.object(no_pass_module, "_sftp_read_text",
                             return_value="ssh-ed25519 AAAA"), \
                patch.object(no_pass_module, "_sftp_write_text"), \
                patch.object(no_pass_module, "_remote_mkdir"), \
                patch.object(no_pass_module, "_paramiko_exec",
                             return_value=(0, "", "")), \
                patch.object(no_pass_module, "run_parallel",
                             side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                no_pass_module._remote_no_pass_target(
                    request, target, "pw", "rootpw")
        sftp.remove.assert_any_call(
            f"/tmp/sprinkler_nopass_askpass_{os.getpid()}.sh")


if __name__ == "__main__":
    unittest.main()
