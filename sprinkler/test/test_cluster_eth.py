import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.base.cluster_eth import (
    GET_IF_COMMAND,
    _request_from_args,
    cluster_eth,
    get_interfaces_from_nodes,
)
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature


def _result(stdout="eth0 eth1\n", host="127.0.0.1", target="localhost"):
    return {"ok": True, "rc": 0, "stdout": stdout, "stderr": "",
            "host": host, "target": target, "cabinet_name": "",
            "error_type": ""}


class ClusterEthTest(unittest.TestCase):
    def test_no_target_is_local(self):
        args = get_args_parser().parse_args(["-cluster-eth"])
        with patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)

    def test_structured_interfaces_are_collected(self):
        request = RunRequest(feature="cluster_eth", targets=(local_target("cpu_os"),))
        with patch("sprinkler.auto.base.cluster_eth.execute_commands",
                   return_value=[_result("eth1 eth0\n")]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["interfaces"], ["eth0", "eth1"])
        self.assertEqual(result.data["rows"][0]["interfaces"], ["eth1", "eth0"])
        self.assertEqual(run.call_args.args[1], [GET_IF_COMMAND])

    def test_failed_command_is_reported(self):
        request = RunRequest(feature="cluster_eth", targets=(local_target("cpu_os"),))
        bad = {**_result(), "ok": False, "rc": 1, "stderr": "ip: not found"}
        with patch("sprinkler.auto.base.cluster_eth.execute_commands", return_value=[bad]):
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["interfaces"], [])
        self.assertIn("ip: not found", result.errors[0])

    def test_get_interfaces_accepts_pre_resolved_targets(self):
        args = get_args_parser().parse_args(["-cluster-eth"])
        remote = ConnectionTarget(name="192.0.2.1", host="192.0.2.1")
        with patch("sprinkler.auto.base.cluster_eth.execute_commands",
                   return_value=[_result(host="192.0.2.1")]) as run:
            names = get_interfaces_from_nodes(args, _SilentLog(), targets=[remote])
        self.assertEqual(names, ["eth0", "eth1"])
        self.assertEqual(run.call_args.args[0].targets, (remote,))

    def test_cli_prints_interface_summary(self):
        args = get_args_parser().parse_args(["-cluster-eth"])
        with patch("sprinkler.auto.base.cluster_eth.execute_commands",
                   return_value=[_result()]), \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            cluster_eth(args)
        self.assertIn("export HCCL_SOCKET_IFNAME=eth0,eth1", output.getvalue())


class _SilentLog:
    def info(self, message):
        pass

    def fail(self, message):
        pass

    def write_target_results(self, target_name, results):
        pass


if __name__ == "__main__":
    unittest.main()
