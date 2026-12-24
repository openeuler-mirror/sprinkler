import unittest

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.planning.eid_pairs import host_device_eid_pairs
from sprinkler.auto.bandwidth.planning.ping_check import PingCheckRunner
from sprinkler.auto.bandwidth.planning.remote_ping_check import (
    build_remote_ping_pairs,
    resolve_ping_modes,
)
from sprinkler.auto.bandwidth.topology.inventory import ClusterInventoryBuilder
from sprinkler.auto.bandwidth.topology.rootinfo import RootInfoTopology
from sprinkler.connect.local_os import LocalOSConnector
from sprinkler.connect.targets import ConnectionTarget, local_target


def eid(seed):
    return f"{seed:032x}"


def make_topology(ranks=(4, 5, 6, 7)):
    rootinfo = {
        "version": "2.0",
        "rank_list": [
            {"device_id": rank, "local_id": rank,
             "level_list": [{"net_layer": 0, "rank_addr_list": [
                 {"addr_type": "EID", "addr": eid(0x1000 * (rank + 1)),
                  "ports": [f"0/{rank}"]}]}]}
            for rank in ranks
        ],
    }
    edges = [
        {"net_layer": 0, "link_type": "PEER2PEER", "topo_type": "CLOS",
         "topo_instance_id": 0, "local_a": left, "local_b": right,
         "local_a_ports": [f"0/{left}"], "local_b_ports": [f"0/{right}"],
         "position": "DEVICE"}
        for left in ranks for right in ranks if left < right
    ]
    return RootInfoTopology.from_data(
        rootinfo, topo_data={"version": "2.0", "hardware_type": "Atlas 850", "edge_list": edges})


def make_host_pairs(ranks):
    return {rank: [eid(0x2000 * (rank + 1)), eid(0x3000 * (rank + 1))] for rank in ranks}


class RemotePingCheckTest(unittest.TestCase):
    def setUp(self):
        self.target = ConnectionTarget(name="node-a", host="10.0.0.1")
        self.topology = make_topology()
        self.host_pairs = make_host_pairs((4, 5, 6, 7))
        self.inventory = ClusterInventoryBuilder().from_topology(
            self.target, self.topology, self.host_pairs)

    def test_default_modes_depend_on_rank_count(self):
        self.assertEqual(resolve_ping_modes(None, [4]), ["h2d", "d2h"])
        self.assertEqual(resolve_ping_modes(None, [4, 5]), ["h2d", "d2h", "d2d"])

    def test_explicit_modes_are_not_restricted(self):
        self.assertEqual(resolve_ping_modes("d2d", [4]), ["d2d"])
        self.assertEqual(resolve_ping_modes("xd2d", [4]), ["xd2d"])
        self.assertEqual(resolve_ping_modes("h2d,d2h", [4]), ["h2d", "d2h"])
        self.assertEqual(resolve_ping_modes("all", [4]), ["h2d", "d2h", "d2d"])

    def test_rank_must_exist_on_target(self):
        with self.assertRaisesRegex(ValueError, "available ranks: 4,5,6,7"):
            build_remote_ping_pairs(
                self.topology, self.host_pairs, self.inventory, self.target,
                [3], ["h2d"])

    def test_default_plan_builds_h2d_d2h_and_d2d_pairs(self):
        pairs = build_remote_ping_pairs(
            self.topology, self.host_pairs, self.inventory, self.target,
            [4, 5], ["h2d", "d2h", "d2d"])
        self.assertEqual({"intra_h2d", "intra_d2h", "intra_d2d"},
                         {pair["kind"] for pair in pairs})
        self.assertTrue(all(pair["execution_host"] == "10.0.0.1" for pair in pairs))

    def test_xd2d_mode_is_planned_from_the_snapshot(self):
        pairs = build_remote_ping_pairs(
            self.topology, self.host_pairs, self.inventory, self.target,
            [4, 5], ["xd2d"])
        self.assertTrue(pairs)
        self.assertEqual({"xboard_d2d"}, {pair["kind"] for pair in pairs})

    def test_runner_executes_h2d_and_d2h_through_cpu_os(self):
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
        self.assertTrue(all(targets[0].user == "tester" for targets, _commands in fake.calls))

    def test_default_runner_uses_local_connector_for_local_target(self):
        args = get_args_parser().parse_args([])
        target = local_target("cpu_os")
        runner = PingCheckRunner(args=args, targets=[target])
        self.assertIsInstance(runner.ssh_runner._connector_for(target), LocalOSConnector)

    def test_default_runner_without_targets_still_routes_local(self):
        args = get_args_parser().parse_args([])
        target = local_target("cpu_os")
        runner = PingCheckRunner(args=args)
        self.assertIsInstance(runner.ssh_runner._connector_for(target), LocalOSConnector)


class FakeSSH:
    def __init__(self):
        self.calls = []

    def run(self, targets, commands=None, on_result=None, deferred_provider=None):
        self.calls.append((targets, commands or []))
        return [
            {"ok": True, "rc": 0, "cmd": command, "target": targets[0].name,
             "host": targets[0].host, "user": targets[0].user,
             "password": targets[0].password, "stdout": "", "stderr": "",
             "error_type": "", "elapsed": 0.1, "backend": "fake"}
            for command in commands or []
        ]


if __name__ == "__main__":
    unittest.main()
