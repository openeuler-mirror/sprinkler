import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.base import cluster_nopass as nopass_module
from sprinkler.connect.targets import ConnectionTarget
from sprinkler.execution import RunRequest, run_feature


class ClusterNopassMigrationTest(unittest.TestCase):
    def test_request_from_args(self):
        args = get_args_parser().parse_args([
            "-cluster-nopass", "-ip", "10.0.0.1,10.0.0.2",
            "-user", "root", "-pwd", "pw1,pw2", "-all-p2p", "-fix-pub"])
        request = nopass_module._request_from_args(args)
        self.assertEqual(request.feature, "cluster_nopass")
        self.assertEqual([target.host for target in request.targets],
                         ["10.0.0.1", "10.0.0.2"])
        self.assertTrue(request.options["all_p2p"])
        self.assertTrue(request.options["fix_pub"])

    def test_request_handler_uses_request_targets(self):
        targets = (
            ConnectionTarget(name="a", host="10.0.0.1", user="root", password="p1"),
            ConnectionTarget(name="b", host="10.0.0.2", user="tester", password="p2"),
        )
        request = RunRequest(
            feature="cluster_nopass", targets=targets,
            options={"all_p2p": True, "fix_pub": True}, parallel=4)
        with patch.object(nopass_module, "cluster_nopass", return_value=0) as run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        legacy_args = run.call_args.args[0]
        self.assertEqual(legacy_args.ip, "10.0.0.1,10.0.0.2")
        self.assertEqual(legacy_args.user, "root,tester")
        self.assertEqual(legacy_args.pwd, "p1,p2")
        self.assertEqual(legacy_args.parallel, 4)
        self.assertTrue(legacy_args.all_p2p)
        self.assertTrue(legacy_args.fix_pub)

    def test_cli_wrapper_uses_request(self):
        args = get_args_parser().parse_args([
            "-cluster-nopass", "-ip", "10.0.0.1", "-user", "root", "-pwd", "pw"])
        with patch.object(nopass_module, "cluster_nopass", return_value=0) as run, \
             patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             redirect_stdout(io.StringIO()):
            rc = nopass_module.cluster_nopass_request_execute(args)
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.args[0].ip, "10.0.0.1")

    def test_cluster_nopass_is_registered(self):
        from sprinkler.execution import list_features
        self.assertIn("cluster_nopass", {spec.name for spec in list_features()})


if __name__ == "__main__":
    unittest.main()
