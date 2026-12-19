import os
import threading
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.planning import remote_ping_check as remote_mod
from sprinkler.auto.bandwidth.planning.ping_check import _request_from_args
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature


class PingCheckRequestTest(unittest.TestCase):
    def test_build_request_from_cli_args(self):
        argv = ["sprinkler", "-ping-check", "-ip", "192.0.2.1",
                "-rank", "0-1", "-mode", "h2d", "-d2d-mode", "alltoall"]
        args = get_args_parser().parse_args(argv[1:])
        with patch("sys.argv", argv), patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertEqual(request.feature, "ping_check")
        self.assertEqual(request.targets[0].host, "192.0.2.1")
        self.assertEqual(request.options["rank"], "0-1")
        self.assertEqual(request.options["mode"], "h2d")
        self.assertEqual(request.options["d2d_mode"], "alltoall")

    def test_omitted_mode_is_not_sent(self):
        argv = ["sprinkler", "-ping-check", "-ip", "192.0.2.1", "-rank", "0"]
        args = get_args_parser().parse_args(argv[1:])
        with patch("sys.argv", argv), patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertNotIn("mode", request.options)

    def test_handler_plans_and_runs_through_request(self):
        target = ConnectionTarget(
            name="192.0.2.1", host="192.0.2.1", meta={"kind": "cpu_os"})
        request = RunRequest(
            feature="ping_check", targets=(target,),
            options={"rank": "0-1", "mode": "h2d", "d2d_mode": "many-to-one"})
        sentinel = object()
        with patch.object(remote_mod, "collect_remote_ping_pairs",
                          return_value=[{"kind": "intra_h2d"}]) as collect, \
             patch.object(remote_mod, "PingCheckRunner") as runner_cls, \
             patch.object(remote_mod, "create_request_runner",
                          return_value=sentinel):
            runner_cls.return_value.run.return_value = [{"ok": True, "host": target.host}]
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["target_results"][0]["host"], target.host)
        self.assertTrue(result.data["target_results"][0]["ok"])
        self.assertEqual(result.data["modes"], ["h2d"])
        self.assertEqual(result.data["ranks"], [0, 1])
        self.assertEqual(len(result.data["pairs"]), 1)
        self.assertEqual(collect.call_args.args[1], [target])
        runner = runner_cls.call_args.kwargs
        self.assertIs(runner["ssh_runner"], sentinel)
        self.assertEqual(runner["args"].parallel, request.parallel)
        settings = collect.call_args.args[0]
        self.assertEqual(settings.parallel, request.parallel)
        self.assertEqual(settings.d2d_mode, "many-to-one")

    def test_local_request_uses_local_pair_plan_and_executor(self):
        request = RunRequest(
            feature="ping_check", targets=(local_target("cpu_os"),),
            options={"rank": "0", "mode": "h2d"})
        with patch.object(remote_mod, "collect_remote_ping_pairs") as collect, \
             patch.object(remote_mod.EidPairPlanContext, "plan",
                          return_value=(None, [0], [{"kind": "intra_h2d"}])), \
             patch.object(remote_mod, "PingCheckRunner") as runner_cls, \
             patch.object(remote_mod, "create_request_runner",
                          return_value=object()), \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True):
            runner_cls.return_value.run.return_value = [{"ok": True}]
            result = run_feature(request)
        self.assertTrue(result.ok)
        collect.assert_not_called()
        self.assertEqual(result.data["modes"], ["h2d"])
        self.assertEqual(result.data["ranks"], [0])

    def test_remote_planning_failure_keeps_other_target_result(self):
        bad = ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"})
        good = ConnectionTarget(name="node-b", host="10.0.0.2", meta={"kind": "cpu_os"})
        request = RunRequest(
            feature="ping_check", targets=(bad, good), parallel=2,
            options={"rank": "0-1", "mode": "h2d"})

        def collect_one(settings, targets, ranks, modes):
            target = targets[0]
            if target.host == bad.host:
                raise ValueError("rank [0,1] not available on node-a")
            return [{"kind": "intra_h2d", "execution_host": good.host}]

        with patch.object(remote_mod, "collect_remote_ping_pairs",
                          side_effect=collect_one), \
             patch.object(remote_mod, "PingCheckRunner") as runner_cls, \
             patch.object(remote_mod, "create_request_runner", return_value=object()):
            runner_cls.return_value.run.return_value = [{"ok": True, "host": good.host}]
            result = run_feature(request)
        self.assertFalse(result.ok)
        by_host = {item["host"]: item for item in result.data["target_results"]}
        self.assertFalse(by_host[bad.host]["ok"])
        self.assertTrue(by_host[good.host]["ok"])
        self.assertTrue(any("rank" in error for error in by_host[bad.host]["errors"]))
        self.assertEqual(len(result.data["pairs"]), 1)
        self.assertEqual([item["host"] for item in result.targets], [good.host])

    def test_remote_planning_runs_targets_concurrently(self):
        targets = (
            ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"}),
            ConnectionTarget(name="node-b", host="10.0.0.2", meta={"kind": "cpu_os"}),
        )
        request = RunRequest(
            feature="ping_check", targets=targets, parallel=2,
            options={"rank": "0-1", "mode": "h2d"})
        barrier = threading.Barrier(2)

        def collect_one(settings, target_list, ranks, modes):
            barrier.wait(timeout=2)
            return [{"kind": "intra_h2d", "execution_host": target_list[0].host}]

        with patch.object(remote_mod, "collect_remote_ping_pairs",
                          side_effect=collect_one), \
             patch.object(remote_mod, "PingCheckRunner") as runner_cls, \
             patch.object(remote_mod, "create_request_runner", return_value=object()):
            runner_cls.return_value.run.return_value = [
                {"ok": True, "host": target.host} for target in targets]
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.data["target_results"]), 2)


if __name__ == "__main__":
    unittest.main()
