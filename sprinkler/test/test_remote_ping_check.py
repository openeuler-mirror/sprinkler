import unittest
from contextlib import redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.planning.eid_pairs import host_device_eid_pairs
from sprinkler.auto.bandwidth.planning.ping_check import PingCheckRunner, ping_check_execute
from sprinkler.auto.bandwidth.planning.remote_ping_check import (
    build_remote_ping_pairs,
    resolve_ping_modes,
)
from sprinkler.auto.bandwidth.topology.inventory import (
    ClusterInventoryBuilder,
    ClusterInventoryCollector,
)
from sprinkler.auto.bandwidth.topology.rootinfo import RootInfoTopology
from sprinkler.connect.targets import ConnectionTarget


def eid(seed):
    return f"{seed:032x}"


def make_topology(ranks=(4, 5, 6, 7)):
    rootinfo = {
        "version": "2.0",
        "rank_list": [
            {
                "device_id": rank,
                "local_id": rank,
                "level_list": [{
                    "net_layer": 0,
                    "rank_addr_list": [{
                        "addr_type": "EID",
                        "addr": eid(0x1000 * (rank + 1)),
                        "ports": [f"0/{rank}"],
                    }],
                }],
            }
            for rank in ranks
        ],
    }
    edges = [
        {
            "net_layer": 0, "link_type": "PEER2PEER", "topo_type": "CLOS",
            "topo_instance_id": 0, "local_a": left, "local_b": right,
            "local_a_ports": [f"0/{left}"], "local_b_ports": [f"0/{right}"],
            "position": "DEVICE",
        }
        for left in ranks for right in ranks if left < right
    ]
    return RootInfoTopology.from_data(
        rootinfo, topo_data={"version": "2.0", "hardware_type": "Atlas 850", "edge_list": edges})


def make_host_pairs(ranks):
    return {
        rank: [eid(0x2000 * (rank + 1)), eid(0x3000 * (rank + 1))]
        for rank in ranks
    }


class RemotePingCheckTest(unittest.TestCase):
    def setUp(self):
        self.target = ConnectionTarget(name="node-a", host="10.0.0.1")
        self.topology = make_topology()
        self.host_pairs = make_host_pairs((4, 5, 6, 7))
        self.inventory = ClusterInventoryBuilder().from_topology(
            self.target, self.topology, self.host_pairs)

    def test_default_modes_depend_on_rank_count(self):
        self.assertEqual(resolve_ping_modes(None, [4]), ["h2d", "d2h"])
        self.assertEqual(resolve_ping_modes("", [4, 5]), ["h2d", "d2h", "d2d"])
        self.assertEqual(resolve_ping_modes("all", [4, 5]), ["h2d", "d2h", "d2d"])

    def test_single_rank_only_allows_h2d_or_d2h(self):
        self.assertEqual(resolve_ping_modes("h2d,d2h", [4]), ["h2d", "d2h"])
        for mode in ("d2d", "all", "xd2d"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                resolve_ping_modes(mode, [4])

    def test_rank_must_exist_on_target(self):
        with self.assertRaisesRegex(ValueError, "rank \\[3\\].*available ranks: 4,5,6,7"):
            build_remote_ping_pairs(
                self.topology, self.host_pairs, self.inventory, self.target,
                [3], ["h2d"])

    def test_h2d_d2h_require_host_device_eids(self):
        with self.assertRaisesRegex(ValueError, "host/device EID missing"):
            build_remote_ping_pairs(
                self.topology, {}, self.inventory, self.target, [4], ["h2d"])

    def test_host_pair_collection_has_no_control_host_fallback(self):
        manager = MagicMock()
        manager.run_command.return_value = {"ok": False, "stdout": "", "stderr": "missing"}
        collector = ClusterInventoryCollector(SimpleNamespace(), manager)
        with patch("sprinkler.auto.bandwidth.topology.inventory.get_host_and_device_pairs",
                   side_effect=AssertionError("control-host fallback used")):
            self.assertEqual({}, collector.read_host_device_pairs(
                None, self.target, [4], local_fallback=False))

    def test_default_plan_builds_h2d_d2h_and_d2d_pairs(self):
        pairs = build_remote_ping_pairs(
            self.topology, self.host_pairs, self.inventory, self.target,
            [4, 5], ["h2d", "d2h", "d2d"])
        self.assertEqual(5, len(pairs))
        self.assertEqual({"intra_h2d", "intra_d2h", "intra_d2d"},
                         {pair["kind"] for pair in pairs})
        self.assertTrue(all(pair["execution_host"] == "10.0.0.1" for pair in pairs))

    def test_runner_executes_h2d_on_cpu_os_and_d2h_through_cpu_os(self):
        args = get_args_parser().parse_args([])
        pairs = host_device_eid_pairs("h2d", [4], self.host_pairs)
        pairs += host_device_eid_pairs("d2h", [4], self.host_pairs)
        for pair in pairs:
            pair["execution_host"] = self.target.host
        target = ConnectionTarget(name="node-a", host="10.0.0.1", user="tester", password="pw")
        runner = PingCheckRunner(args=args, targets=[target])
        fake = FakeSSH()
        runner.ssh_runner = fake

        results = runner.run(pairs)

        self.assertEqual(2, len(results))
        self.assertTrue(all(result["ok"] for result in results))
        self.assertEqual(2, len(fake.calls))
        self.assertTrue(all(call_targets[0].user == "tester" and
                            call_targets[0].password == "pw"
                            for call_targets, _commands in fake.calls))
        commands = [command for _targets, items in fake.calls for command in items]
        self.assertTrue(any(command.startswith("ping6 ") for command in commands))
        self.assertTrue(any("ssh -tt" in command and "root@" in command for command in commands))

    def test_cli_omitted_mode_is_passed_as_none(self):
        args = get_args_parser().parse_args(["-ping-check", "-ip", "192.0.2.1", "-rank", "4"])
        outcome = {
            "ranks": [4],
            "modes": ["h2d", "d2h"],
            "pairs": [],
            "targets": [self.target],
            "results": [{
                "ok": True, "target": "intra_h2d:CPU->NPU4", "host": "192.0.2.1",
                "cmd": "ping6 x", "loss_percent": 0,
            }],
        }
        with TemporaryDirectory() as log_root, \
                patch("sprinkler.auto.bandwidth.planning.remote_ping_check.run_remote_ping_check",
                      return_value=outcome) as remote, \
                patch("sprinkler.utils.utils.argv_has_flag", return_value=False), \
                redirect_stdout(StringIO()):
            args.log_root = log_root
            rc = ping_check_execute(args)
        self.assertEqual(0, rc)
        self.assertIsNone(remote.call_args.kwargs["mode"])


class FakeSSH:
    def __init__(self):
        self.calls = []

    def run(self, targets, commands=None, on_result=None, deferred_provider=None):
        self.calls.append((targets, commands or []))
        return [
            {
                "ok": True, "rc": 0, "cmd": command, "target": targets[0].name,
                "host": targets[0].host, "user": targets[0].user,
                "password": targets[0].password, "stdout": "", "stderr": "",
                "error_type": "", "elapsed": 0.1, "backend": "fake",
            }
            for command in commands or []
        ]


if __name__ == "__main__":
    unittest.main()
