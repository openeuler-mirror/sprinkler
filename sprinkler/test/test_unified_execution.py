import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sprinkler.connect.local_os import LocalOSConnector
from sprinkler.connect.ssh.bmc import SSHBMCConnector
from sprinkler.connect.ssh.os import SSHOSConnector
from sprinkler.connect.targets import ConnectionTarget, TargetContext, local_target
from sprinkler.execution import RunRequest, create_request_runner, execute_commands, run_feature


def _empty_args(**overrides):
    values = dict(ip="", node="", sp="", ca="", xlsx="", remote_plan="",
                  user="root", pwd="")
    values.update(overrides)
    return SimpleNamespace(**values)


class UnifiedExecutionTest(unittest.TestCase):
    def test_no_remote_selector_is_local(self):
        with patch.dict(os.environ, {}, clear=True):
            targets = TargetContext(_empty_args()).get_run_targets("cpu_os")
        self.assertEqual(len(targets), 1)
        self.assertTrue(targets[0].is_local)

    def test_remote_credentials_are_bound_per_target(self):
        args = _empty_args(ip="192.0.2.1,192.0.2.2", user="root,admin", pwd="p1,p2")
        with patch.dict(os.environ, {}, clear=True):
            targets = TargetContext(args).get_run_targets("cpu_os")
        self.assertEqual([target.host for target in targets], ["192.0.2.1", "192.0.2.2"])
        self.assertEqual([target.user for target in targets], ["root", "admin"])

    def test_response_cannot_fall_back_to_local(self):
        args = _empty_args(xlsx="/definitely/missing.xlsx")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(FileNotFoundError):
                TargetContext(args).get_run_targets("cpu_os")

    def test_feature_without_local_support_rejects_local(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "does not support local"):
                TargetContext(_empty_args()).get_run_targets("cpu_os", allow_local=False)

    def test_request_normalises_targets(self):
        target = local_target("cpu_os")
        request = RunRequest(feature="x", targets=[target], options={"a": 1})
        self.assertEqual(request.targets, (target,))
        self.assertEqual(request.parallel, 8)

    def test_local_commands_use_unified_result_shape(self):
        request = RunRequest(feature="cpu_perf_query", targets=(local_target("cpu_os"),),
                             timeout=5)
        results = execute_commands(request, ["printf hello", "printf bad >&2; exit 7"])
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["stdout"], "hello")
        self.assertEqual(results[0]["backend"], "local")
        self.assertFalse(results[1]["ok"])
        self.assertEqual(results[1]["rc"], 7)

    def test_local_targets_run_concurrently(self):
        state = {"active": 0, "peak": 0}
        lock = threading.Lock()

        def fake_run(self, target, cmd):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.2)
            with lock:
                state["active"] -= 1
            return self.result_processor.make(
                target, cmd, True, 0, "", "ok", "", 0.0, self.backend_name())

        request = RunRequest(feature="x", targets=tuple(local_target("cpu_os") for _ in range(3)),
                             parallel=3)
        with patch.object(LocalOSConnector, "_run_local_command", fake_run):
            results = execute_commands(request, ["check"])
        self.assertEqual(state["peak"], 3)
        self.assertEqual(len(results), 3)

    def test_execute_commands_dispatches_per_target_commands(self):
        targets = tuple(local_target("cpu_os") for _ in range(2))
        request = RunRequest(feature="x", targets=targets, parallel=2)
        results = execute_commands(request, [["printf first"], ["printf second"]])
        self.assertEqual([result["stdout"] for result in results], ["first", "second"])

    def test_mixed_local_and_remote_targets_are_rejected(self):
        request = RunRequest(
            feature="x", targets=(local_target("cpu_os"),
                                  ConnectionTarget(name="remote", host="192.0.2.1")))
        with self.assertRaisesRegex(ValueError, "mixed"):
            create_request_runner(request)

    def test_runner_selects_connector_from_each_target_kind(self):
        request = RunRequest(feature="ssh_check", targets=(
            ConnectionTarget(name="node-a", host="192.0.2.1", meta={"kind": "cpu_os"}),
            ConnectionTarget(name="bmc-a", host="192.0.2.2", meta={"kind": "cpu_bmc"}),
        ))
        runner = create_request_runner(request)
        self.assertIsInstance(runner.connector_factory(request.targets[0]), SSHOSConnector)
        self.assertIsInstance(runner.connector_factory(request.targets[1]), SSHBMCConnector)

    def test_runner_rejects_unknown_target_kind(self):
        request = RunRequest(feature="ssh_check", targets=(
            ConnectionTarget(name="typo", host="192.0.2.1", meta={"kind": "cpu-bmc"}),
        ))
        with self.assertRaisesRegex(ValueError, "unknown target kind: cpu-bmc"):
            create_request_runner(request)

    def test_migrated_features_have_lazy_import_entries(self):
        from sprinkler import execution

        expected = {
            "cpu_perf_query", "npu_bin_check", "flops", "npu_resource_check",
            "npu_resource_kill", "device_online", "cluster_eth", "config_hugepage",
            "stop_firewall", "check_version", "ssh_check", "ping_check", "npu_ip",
            "pairs", "execute_npu", "pn_check", "cluster_nopass", "no_pass",
            "urma_bandwidth", "urma_cmd", "pta_test",
        }
        self.assertEqual(expected, set(execution._FEATURE_MODULES))


if __name__ == "__main__":
    unittest.main()
