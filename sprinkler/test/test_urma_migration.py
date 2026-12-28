import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.core import command_preview as preview_module
from sprinkler.auto.bandwidth.core import runner as runner_module
from sprinkler.auto.bandwidth.planning import eid_pairs as eid_pairs_module
from sprinkler.auto.bandwidth.uboe import planner as uboe_planner
from sprinkler.auto.bandwidth.urma.executor import UrmaCommandExecutor, UrmaRemoteProcessHandle
from sprinkler.auto.bandwidth.urma.results import fatal_output_reason
from sprinkler.auto.bandwidth.urma.show_resolver import UrmaShowResolver
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature


class UrmaMigrationTest(unittest.TestCase):
    def _remote_targets(self):
        return (
            ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"}),
            ConnectionTarget(name="node-b", host="10.0.0.2", meta={"kind": "cpu_os"}),
        )

    def test_bandwidth_request_from_cli(self):
        args = get_args_parser().parse_args(
            ["-urma-bandwidth", "-mode", "h2d", "-rank", "0-1"])
        request = runner_module._request_from_args(args, "urma_bandwidth")
        self.assertEqual(request.feature, "urma_bandwidth")
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["mode"], "h2d")
        self.assertEqual(request.options["rank"], "0-1")
        settings = runner_module._urma_settings(request)
        self.assertIs(settings._request, request)

    def test_snapshot_plan_marks_intra_pairs_for_remote_execution(self):
        target = ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"})
        snapshot = eid_pairs_module.PairPlanSnapshot(
            topology=None,
            host_device_pairs={0: ["00000000000000000000000000000001",
                                   "00000000000000000000000000000002"]},
            inventory={}, target=target)
        context = eid_pairs_module.EidPairPlanContext.from_snapshot(
            snapshot, {"mode": "h2d", "rank": "0"})
        _, ranks, pairs = context.plan()
        self.assertEqual(ranks, [0])
        self.assertEqual(pairs[0]["execution_host"], "10.0.0.1")

    def test_remote_bandwidth_runs_each_target_independently(self):
        targets = self._remote_targets()
        request = RunRequest(
            feature="urma_bandwidth", targets=targets,
            options={"mode": "h2d", "rank": "0"})
        calls = []

        def fake_run(settings, run_log):
            target = settings._request.targets[0]
            calls.append(settings)
            return [{"ok": True, "host": target.host, "target": target.name}]

        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch.object(runner_module, "collect_target_snapshot",
                          side_effect=[object(), object()]) as collect, \
             patch.object(runner_module, "run_urma_bandwidth", side_effect=fake_run) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(collect.call_count, 2)
        self.assertEqual(run.call_count, 2)
        self.assertEqual([item["host"] for item in result.data["target_results"]],
                         ["10.0.0.1", "10.0.0.2"])
        by_host = {settings._request.targets[0].host: settings for settings in calls}
        self.assertEqual(by_host["10.0.0.1"]._request.targets, (targets[0],))
        self.assertIsNotNone(by_host["10.0.0.1"]._snapshot)

    def test_local_bandwidth_uses_the_same_target_snapshot_path(self):
        target = local_target("cpu_os")
        request = RunRequest(
            feature="urma_bandwidth", targets=(target,),
            options={"mode": "h2d", "rank": "0"})
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
                patch.object(runner_module, "collect_target_snapshot",
                             return_value=object()) as collect, \
                patch.object(runner_module, "check_cpu_hugepages") as hugepages, \
                patch.object(runner_module, "run_urma_bandwidth",
                             return_value=[{"ok": True, "host": target.host}]):
            result = run_feature(request)
        self.assertTrue(result.ok, result.errors)
        collect.assert_called_once()
        hugepages.assert_called_once()
        self.assertEqual(result.data["target_results"][0]["host"], target.host)

    def test_local_uboe_does_not_use_remote_discovery(self):
        snapshot = eid_pairs_module.PairPlanSnapshot(
            topology=None, host_device_pairs={}, inventory={},
            target=local_target("cpu_os"))
        args = SimpleNamespace(_snapshot=snapshot)
        with patch.object(uboe_planner, "plan_uboe_pairs",
                          return_value=([0], [{"ok": True}])) as local_plan, \
                patch.object(uboe_planner, "plan_uboe_for_target") as remote_plan, \
                patch.object(uboe_planner, "_run_traffic", return_value=[]):
            uboe_planner.run_uboe_bandwidth(args, MagicMock())
        remote_plan.assert_not_called()
        local_plan.assert_called_once_with(args)

    def test_local_uboe_command_preview_does_not_use_remote_discovery(self):
        snapshot = eid_pairs_module.PairPlanSnapshot(
            topology=None, host_device_pairs={}, inventory={},
            target=local_target("cpu_os"))
        action = preview_module.UrmaCommandAction(
            SimpleNamespace(_snapshot=snapshot), MagicMock())
        builder = MagicMock()
        builder.plan_commands.return_value = [{"ok": True}]
        with patch("sprinkler.auto.bandwidth.uboe.pairs.plan_uboe_pairs",
                   return_value=([0], [{"ok": True}])) as local_plan, \
                patch("sprinkler.auto.bandwidth.uboe.commands.UboeCommandBuilder",
                      return_value=builder), \
                patch("sprinkler.auto.bandwidth.uboe.planner.plan_uboe_for_target") as remote_plan:
            commands, _ranks, _pairs = action.run_uboe()
        self.assertEqual(commands, [{"ok": True}])
        remote_plan.assert_not_called()
        local_plan.assert_called_once()

    def test_remote_bandwidth_isolates_target_failure(self):
        targets = self._remote_targets()
        request = RunRequest(
            feature="urma_bandwidth", targets=targets,
            options={"mode": "h2d", "rank": "0"})

        def collect_one(target, settings):
            if target.host == "10.0.0.1":
                raise RuntimeError("ssh failed")
            return object()

        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch.object(runner_module, "collect_target_snapshot",
                          side_effect=collect_one), \
             patch.object(runner_module, "run_urma_bandwidth",
                          return_value=[{"ok": True}]) as run:
            result = run_feature(request)
        self.assertFalse(result.ok)
        self.assertEqual(run.call_count, 1)
        self.assertFalse(result.data["target_results"][0]["ok"])
        self.assertTrue(result.data["target_results"][1]["ok"])

    def test_remote_urma_cmd_previews_each_target(self):
        targets = self._remote_targets()
        request = RunRequest(
            feature="urma_cmd", targets=targets,
            options={"mode": "h2d", "rank": "0"})
        action = MagicMock()
        action.run.return_value = 0
        action.commands = [{"ok": True, "ready": True}]
        snapshots = {"10.0.0.1": object(), "10.0.0.2": object()}

        def snapshot_for(target, settings):
            return snapshots[target.host]

        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch.object(preview_module, "collect_target_snapshot",
                          side_effect=snapshot_for), \
             patch.object(preview_module, "UrmaCommandAction",
                          return_value=action) as action_cls:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(action_cls.call_count, 2)
        self.assertEqual(len(result.data["target_results"]), 2)
        self.assertEqual(len(result.targets), 2)

    def test_remote_pairs_plans_each_target_locally(self):
        targets = self._remote_targets()
        request = RunRequest(
            feature="pairs", targets=targets,
            options={"mode": "h2d", "rank": "0"})
        seen = []

        def fake_plan(context):
            seen.append(context)
            return None, [0], [{"kind": "intra_h2d", "link": "topo", "ok": True}]

        with patch.object(eid_pairs_module, "collect_target_snapshot",
                          side_effect=[object(), object()]), \
             patch.object(eid_pairs_module.EidPairPlanContext, "plan", fake_plan):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(seen), 2)
        self.assertEqual([item["host"] for item in result.data["target_results"]],
                         ["10.0.0.1", "10.0.0.2"])
        self.assertEqual(len(result.data["pairs"]), 2)

    def test_pairs_error_summary_ignores_skipped_no_topo_pairs(self):
        skipped = {"kind": "intra_d2d", "link": "no_topo_mapping", "ok": False,
                   "reason": "no_topo_mapping", "client_rank": 0, "server_rank": 1}
        for real_ok in (True, False):
            with self.subTest(real_ok=real_ok):
                real = {"kind": "intra_d2d", "link": "U0", "ok": real_ok,
                        "reason": "ready" if real_ok else "bad",
                        "client_rank": 0, "server_rank": 1}
                request = RunRequest(
                    feature="pairs", targets=(local_target("cpu_os"),),
                    options={"mode": "d2d", "rank": "0"}, parallel=1)
                with patch.object(eid_pairs_module, "collect_target_snapshot",
                                  return_value=object()), \
                        patch.object(eid_pairs_module.EidPairPlanContext, "plan",
                                     return_value=(None, [0, 1], [skipped, real])):
                    result = run_feature(request)
                self.assertEqual(result.ok, real_ok)
                if real_ok:
                    self.assertEqual(result.errors, [])
                else:
                    self.assertEqual(len(result.errors), 1)
                    self.assertNotIn("no_topo_mapping", result.errors[0])
                    self.assertIn("reason=bad", result.errors[0])

    def test_uboe_xboard_rejected_for_bandwidth_cmd_and_pairs(self):
        target = ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"})
        for feature in ("urma_bandwidth", "urma_cmd", "pairs"):
            with self.subTest(feature=feature):
                request = RunRequest(feature=feature, targets=(target,),
                                     options={"mode": "uboe-xboard"})
                result = run_feature(request)
                self.assertFalse(result.ok)
                self.assertIn("cluster-bw", result.errors[0])

    def test_show_resolver_routes_non_xboard_remote_pair_to_ssh(self):
        pair = {
            "kind": "intra_d2d", "execution_host": "10.0.0.1",
            "client_target": "NPU0", "client_eid32": "a" * 32,
            "client_execute_eid": "10.0.0.201", "client_rank": 0,
            "server_target": "NPU1", "server_eid32": "b" * 32,
            "server_execute_eid": "10.0.0.202", "server_rank": 1,
        }
        side = UrmaShowResolver(object()).side(pair, "client")
        self.assertEqual(side["kind"], "ssh")
        self.assertEqual(side["host"], "10.0.0.1")
        self.assertEqual(side["execute_eid"], "10.0.0.201")

    def test_urma_cmd_handler_returns_commands_from_action(self):
        request = RunRequest(
            feature="urma_cmd", targets=(local_target("cpu_os"),),
            options={"mode": "h2d", "rank": "0"})
        action = MagicMock()
        action.run.return_value = 0
        action.commands = [{"ok": True, "ready": True}]
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch.object(preview_module, "UrmaCommandAction", return_value=action):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.targets, action.commands)

    def test_remote_urma_process_target_reuses_request_credentials(self):
        target = ConnectionTarget(name="node-a", host="10.0.0.1", port=2222,
                                  user="tester", password="secret")
        request = RunRequest(
            feature="urma_bandwidth", targets=(target,), options={"mode": "d2d"})
        executor = UrmaCommandExecutor(
            SimpleNamespace(mode="d2d", duration=30, timeout=60, _request=request))
        handle = UrmaRemoteProcessHandle(
            SimpleNamespace(side={"host": "10.0.0.1", "label": "NPU0", "rank": 0},
                            executor=executor))

        connection = handle.connection_target()

        self.assertEqual((connection.host, connection.port, connection.user, connection.password),
                         ("10.0.0.1", 2222, "tester", "secret"))

    def test_remote_urma_show_target_reuses_request_credentials(self):
        target = ConnectionTarget(name="node-a", host="10.0.0.1", port=2222,
                                  user="tester", password="secret")
        request = RunRequest(
            feature="urma_bandwidth", targets=(target,), options={"mode": "d2d"})
        executor = UrmaCommandExecutor(
            SimpleNamespace(mode="d2d", duration=30, timeout=60, _request=request))
        side = {"host": "10.0.0.1", "label": "NPU0", "rank": 0, "execute_eid": "192.0.2.10"}
        with patch.object(executor.connector, "run_target",
                          return_value=[{"ok": True}]) as run_target:
            executor.run(side, "urma_admin show", timeout=None)

        connection = run_target.call_args.args[0]
        self.assertEqual((connection.host, connection.port, connection.user, connection.password),
                         ("10.0.0.1", 2222, "tester", "secret"))

    def test_jfc_depth_warning_is_not_treated_as_fatal(self):
        warning = "Warning: jfc_depth too SMALL, which may lead to urma_poll_jfc ERROR."
        self.assertEqual(fatal_output_reason(warning), "")
        self.assertEqual(fatal_output_reason(warning, "ERROR: real failure"),
                         "ERROR: real failure")

    def test_remote_stop_runs_on_cpu_host_without_eid_hop(self):
        target = ConnectionTarget(name="node-a", host="10.0.0.1", port=2222,
                                  user="tester", password="secret")
        request = RunRequest(
            feature="urma_bandwidth", targets=(target,), options={"mode": "d2d"})
        executor = UrmaCommandExecutor(
            SimpleNamespace(mode="d2d", duration=30, timeout=60, _request=request))
        side = {"kind": "ssh", "host": "10.0.0.1", "label": "NPU0", "rank": 0,
                "execute_eid": "192.0.2.10"}
        handle = UrmaRemoteProcessHandle(
            SimpleNamespace(side=side, executor=executor, pid="12345"))
        with patch.object(executor.connector, "run_target",
                          return_value=[{"ok": True}]) as run_target:
            handle.stop()
        connection = run_target.call_args.args[0]
        command = run_target.call_args.args[1][0]
        self.assertEqual(connection.host, "10.0.0.1")
        self.assertNotIn("root@192.0.2.10", command)
        self.assertIn("kill -TERM 12345", command)
        self.assertIn("pkill -TERM -P 12345", command)


if __name__ == "__main__":
    unittest.main()
