import io
import os
import unittest
from contextlib import redirect_stdout
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.planning import eid_pairs as eid_pairs_module
from sprinkler.connect.targets import ConnectionTarget
from sprinkler.execution import RunRequest, RunResult, run_feature


def _pair():
    return {"kind": "intra_h2d", "link": "topo", "client_rank": 0,
            "server_rank": 0, "ok": True}


class EidPairsMigrationTest(unittest.TestCase):
    def test_pairs_cli_request_resolves_local_target(self):
        args = get_args_parser().parse_args(["-pairs", "-mode", "h2d", "-rank", "0-1"])
        request = eid_pairs_module._request_from_args(args, "pairs")
        self.assertEqual(request.feature, "pairs")
        self.assertTrue(request.targets[0].is_local)
        self.assertEqual(request.options["mode"], "h2d")
        self.assertEqual(request.options["rank"], "0-1")

    def test_request_context_uses_target_objects_for_remote(self):
        args = get_args_parser().parse_args(
            ["-npu-ip", "-ip", "192.0.2.1", "-user", "tester", "-pwd", "pw"])
        request = eid_pairs_module._request_from_args(args, "npu_ip")
        context = eid_pairs_module.EidPairPlanContext.from_request(
            request, options={**request.options, "mode": "h2d"})
        self.assertTrue(context.remote_selected)
        self.assertEqual(context._target_context().get_targets("cpu_os")[0].host,
                         "192.0.2.1")
        self.assertEqual(context.mode_values, ["h2d"])

    def test_handler_plans_pairs_through_request(self):
        target = ConnectionTarget(
            name="127.0.0.1", host="127.0.0.1",
            meta={"kind": "cpu_os", "source": "local_host"})
        request = RunRequest(feature="npu_ip", targets=(target,),
                             options={"mode": "d2d", "rank": "0"})
        seen = []

        def fake_plan(context):
            seen.append(context.mode_values)
            return None, [0], [_pair()]

        with patch.object(eid_pairs_module.EidPairPlanContext, "plan", fake_plan):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(seen, [["h2d"]])
        self.assertEqual(result.data["ranks"], [0])
        self.assertEqual(result.data["pairs"][0]["kind"], "intra_h2d")

    def test_cli_pairs_execute_uses_request(self):
        args = get_args_parser().parse_args(["-pairs", "-mode", "h2d"])
        with TemporaryDirectory() as log_root, \
                patch.object(eid_pairs_module, "run_feature",
                             return_value=RunResult(feature="pairs", ok=True)) as run, \
                redirect_stdout(io.StringIO()):
            args.log_root = log_root
            rc = eid_pairs_module.pairs_execute(args)
        self.assertEqual(rc, 0)
        request = run.call_args.args[0]
        self.assertEqual(request.feature, "pairs")
        self.assertTrue(request.targets[0].is_local)

    def test_npu_ip_and_pairs_are_registered_features(self):
        from sprinkler.execution import list_features
        names = {spec.name for spec in list_features()}
        self.assertLessEqual({"npu_ip", "pairs"}, names)


if __name__ == "__main__":
    unittest.main()
