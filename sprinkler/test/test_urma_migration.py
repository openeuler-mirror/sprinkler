import io
import os
import threading
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.core import command_preview as preview_module
from sprinkler.auto.bandwidth.core import cluster as cluster_module
from sprinkler.auto.bandwidth.core import runner as runner_module
from sprinkler.auto.bandwidth.planning import eid_pairs as eid_pairs_module
from sprinkler.auto.bandwidth.uboe import planner as uboe_planner_module
from sprinkler.auto.bandwidth.urma.show_resolver import UrmaShowResolver
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, RunResult, run_feature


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
        self.assertEqual(request.options["urma_bandwidth"], [])
        self.assertEqual(request.options["rank"], "0-1")
        settings = runner_module._urma_settings(request)
        self.assertTrue(settings._rank_explicit)
        self.assertIs(settings._request, request)

    def test_bandwidth_request_omits_default_rank_and_tracks_not_explicit(self):
        args = get_args_parser().parse_args(
            ["-urma-bandwidth", "-mode", "xd2d", "-ip", "10.0.0.1"])
        request = runner_module._request_from_args(args, "urma_bandwidth")
        self.assertNotIn("rank", request.options)
        settings = runner_module._urma_settings(request)
        self.assertFalse(settings._rank_explicit)
        self.assertEqual(settings.rank, "0-7")

    def test_bandwidth_handler_runs_legacy_runner(self):
        request = RunRequest(
            feature="urma_bandwidth", targets=(local_target("cpu_os"),),
            options={"mode": "h2d", "rank": "0-1", "urma_bandwidth": []})
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch.object(runner_module, "run_urma_bandwidth",
                          return_value=[{"ok": True}]) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.targets), 1)
        self.assertEqual(run.call_args.args[0].mode, "h2d")
        self.assertEqual(run.call_args.args[0].rank, "0-1")

    def test_bandwidth_phase_planner_uses_request_context(self):
        request = RunRequest(
            feature="urma_bandwidth", targets=(local_target("cpu_os"),),
            options={"mode": "h2d", "rank": "0"})
        settings = runner_module._urma_settings(request)
        seen = []

        def fake_plan(context):
            seen.append(context)
            return None, [0], [{"kind": "intra_h2d"}]

        with patch.object(runner_module.EidPairPlanContext, "plan", fake_plan):
            result = runner_module._plan_phase(settings, None, mode="d2d")
        self.assertEqual(result[1], [0])
        self.assertEqual(seen[0].targets, request.targets)
        self.assertEqual(seen[0].mode_values, ["d2d"])
        self.assertFalse(hasattr(seen[0].args, "ip"))

    def test_bandwidth_ping_precheck_uses_request_targets_and_runner(self):
        request = RunRequest(
            feature="urma_bandwidth", targets=(local_target("cpu_os"),),
            options={"mode": "h2d", "rank": "0"})
        settings = runner_module._urma_settings(request)
        sentinel = object()
        with patch.object(runner_module, "PingPrecheck") as precheck, \
             patch.object(runner_module, "create_request_runner",
                          return_value=sentinel) as make_runner:
            precheck.return_value.run.return_value = ([], [])
            runner_module._ping_precheck(settings, None, [])
        self.assertEqual(precheck.call_args.kwargs["targets"], request.targets)
        self.assertIs(precheck.call_args.kwargs["ssh_runner"], sentinel)
        self.assertIs(precheck.call_args.args[0], settings)
        self.assertIs(make_runner.call_args.args[0], request)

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
        self.assertEqual(result.data["target_results"][0]["host"], "10.0.0.1")
        self.assertEqual(result.data["target_results"][1]["host"], "10.0.0.2")
        self.assertTrue(all(item["ok"] for item in result.data["target_results"]))
        by_host = {settings._request.targets[0].host: settings for settings in calls}
        self.assertEqual(by_host["10.0.0.1"]._request.targets, (targets[0],))
        self.assertEqual(by_host["10.0.0.2"]._request.targets, (targets[1],))
        self.assertIsNotNone(by_host["10.0.0.1"]._snapshot)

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
        self.assertIn("10.0.0.1", result.errors[0])

    def test_uboe_xboard_rejected_for_bandwidth_cmd_and_pairs(self):
        target = ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"})
        for feature in ("urma_bandwidth", "urma_cmd", "pairs"):
            with self.subTest(feature=feature):
                request = RunRequest(
                    feature=feature, targets=(target,),
                    options={"mode": "uboe-xboard"})
                result = run_feature(request)
                self.assertFalse(result.ok)
                self.assertIn("cluster-bw", result.errors[0])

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
        action_hosts = set()
        for call in action_cls.call_args_list:
            action_target = call.kwargs["request"].targets[0]
            action_hosts.add(action_target.host)
            self.assertIs(call.kwargs["snapshot"], snapshots[action_target.host])
        self.assertEqual(action_hosts, {"10.0.0.1", "10.0.0.2"})

    def test_remote_bandwidth_runs_targets_concurrently(self):
        targets = self._remote_targets()
        request = RunRequest(
            feature="urma_bandwidth", targets=targets, parallel=2,
            options={"mode": "h2d", "rank": "0"})
        barrier = threading.Barrier(2)

        def blocking_snapshot(target, settings):
            barrier.wait(timeout=2)
            return object()

        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch.object(runner_module, "collect_target_snapshot",
                          side_effect=blocking_snapshot), \
             patch.object(runner_module, "run_urma_bandwidth",
                          return_value=[{"ok": True}]):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.data["target_results"]), 2)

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
        self.assertEqual(len(result.data["target_results"]), 2)
        self.assertEqual([item["host"] for item in result.data["target_results"]],
                         ["10.0.0.1", "10.0.0.2"])
        self.assertEqual(len(result.data["pairs"]), 2)
        self.assertTrue(all(context.remote_selected is False for context in seen))

    def test_show_resolver_routes_non_xboard_remote_pair_to_ssh(self):
        pair = {
            "kind": "intra_d2d", "execution_host": "10.0.0.1",
            "client_target": "NPU0", "client_eid32": "a" * 32,
            "client_execute_eid": "10.0.0.201", "client_rank": 0,
            "server_target": "NPU1", "server_eid32": "b" * 32,
            "server_execute_eid": "10.0.0.202", "server_rank": 1,
        }
        resolver = UrmaShowResolver(object())
        side = resolver.side(pair, "client")
        self.assertEqual(side["kind"], "ssh")
        self.assertEqual(side["host"], "10.0.0.1")
        self.assertEqual(side["execute_eid"], "10.0.0.201")

    def test_uboe_remote_control_uses_remote_executor(self):
        target = self._remote_targets()[0]
        settings = SimpleNamespace(_snapshot=SimpleNamespace(target=target))
        log = MagicMock()
        executor = MagicMock()
        with patch.object(uboe_planner_module, "plan_uboe_for_target",
                          return_value=([0], [{"ok": True}], executor)), \
             patch.object(uboe_planner_module, "_run_traffic",
                          return_value=[{"ok": True}]) as traffic:
            result = uboe_planner_module.run_uboe_bandwidth(settings, log)
        self.assertEqual(result, [{"ok": True}])
        self.assertIs(traffic.call_args.kwargs["remote_executor"], executor)
        executor.close.assert_called_once()

    def test_cluster_bw_reports_uboe_xboard_unsupported(self):
        with self.assertRaisesRegex(ValueError, "暂不支持"):
            cluster_module.cluster_mode(SimpleNamespace(mode="uboe-xboard"))

    def test_urma_cmd_handler_returns_commands_from_action(self):
        request = RunRequest(
            feature="urma_cmd", targets=(local_target("cpu_os"),),
            options={"mode": "h2d", "rank": "0"})
        action = MagicMock()
        action.run.return_value = 0
        action.commands = [{"ok": True, "ready": True}]
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch.object(preview_module, "UrmaCommandAction", return_value=action) as action_cls:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["rc"], 0)
        self.assertEqual(result.targets, action.commands)
        settings = action_cls.call_args.args[0]
        self.assertFalse(hasattr(settings, "ip"))
        self.assertEqual(action_cls.call_args.kwargs["request"], request)
        self.assertEqual(settings.urma_mode, "write_bw")
        self.assertEqual(settings.duration, 30)

    def test_command_settings_use_request_options_and_defaults(self):
        request = RunRequest(
            feature="urma_cmd", targets=(local_target("cpu_os"),),
            options={"mode": "h2d", "rank": "0"})
        settings = preview_module._command_settings(request)
        self.assertEqual(settings.rank, "0")
        self.assertTrue(settings._rank_explicit)
        self.assertEqual(settings.timeout, request.timeout)
        self.assertFalse(hasattr(settings, "ip"))

        default_request = RunRequest(
            feature="urma_cmd", targets=(local_target("cpu_os"),),
            options={"mode": "h2d"})
        defaults = preview_module._command_settings(default_request)
        self.assertEqual(defaults.rank, "0-7")
        self.assertFalse(defaults._rank_explicit)

    def test_planned_uses_request_aware_context(self):
        request = RunRequest(
            feature="urma_cmd", targets=(local_target("cpu_os"),),
            options={"mode": "h2d", "rank": "0"})
        settings = preview_module._command_settings(request)
        action = preview_module.UrmaCommandAction(settings, None, request=request)
        seen = []

        def fake_plan(context):
            seen.append(context)
            return None, [0], [{"kind": "intra_h2d"}]

        with patch.object(preview_module.EidPairPlanContext, "plan", fake_plan):
            _, ranks, pairs = action._planned()
        self.assertEqual(ranks, [0])
        self.assertEqual(pairs, [{"kind": "intra_h2d"}])
        self.assertEqual(seen[0].targets, request.targets)

    def test_urma_cmd_cli_wrapper_uses_request(self):
        args = get_args_parser().parse_args(["-urma-cmd", "-mode", "h2d"])
        with patch.object(preview_module, "run_feature",
                          return_value=RunResult(feature="urma_cmd", ok=False,
                                                 data={"rc": 1})) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             redirect_stdout(io.StringIO()):
            rc = preview_module.urma_cmd_execute(args)
        self.assertEqual(rc, 1)
        self.assertEqual(run.call_args.args[0].feature, "urma_cmd")

    def test_urma_features_are_registered(self):
        from sprinkler.execution import list_features
        names = {spec.name for spec in list_features()}
        self.assertLessEqual({"urma_bandwidth", "urma_cmd"}, names)


if __name__ == "__main__":
    unittest.main()
