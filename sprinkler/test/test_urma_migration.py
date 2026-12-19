import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.core import command_preview as preview_module
from sprinkler.auto.bandwidth.core import runner as runner_module
from sprinkler.connect.targets import local_target
from sprinkler.execution import RunRequest, RunResult, run_feature


class UrmaMigrationTest(unittest.TestCase):
    def test_bandwidth_request_from_cli(self):
        args = get_args_parser().parse_args(
            ["-urma-bandwidth", "-mode", "h2d", "-rank", "0-1"])
        request = runner_module._request_from_args(args, "urma_bandwidth")
        self.assertEqual(request.feature, "urma_bandwidth")
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["mode"], "h2d")
        self.assertEqual(request.options["urma_bandwidth"], [])
        self.assertEqual(request.options["rank"], "0-1")
        legacy = runner_module._args_from_request(request, "urma_bandwidth")
        self.assertTrue(legacy._rank_explicit)

    def test_bandwidth_request_omits_default_rank_and_tracks_not_explicit(self):
        args = get_args_parser().parse_args(
            ["-urma-bandwidth", "-mode", "xd2d", "-ip", "10.0.0.1"])
        request = runner_module._request_from_args(args, "urma_bandwidth")
        self.assertNotIn("rank", request.options)
        legacy = runner_module._args_from_request(request, "urma_bandwidth")
        self.assertFalse(legacy._rank_explicit)
        self.assertEqual(legacy.rank, "0-7")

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
        self.assertEqual(result.data["rc"], 0)
        self.assertEqual(result.targets, action.commands)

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
