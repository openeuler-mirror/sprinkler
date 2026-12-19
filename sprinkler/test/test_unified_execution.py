import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sprinkler.connect.local_os import LocalOSConnector
from sprinkler.connect.targets import (
    ConnectionTarget,
    TargetContext,
    has_remote_target_selection,
    local_target,
)
from sprinkler.execution import (
    RunRequest,
    create_request_runner,
    execute_command_jobs,
    execute_commands,
    list_features,
    run_feature,
)


def _empty_args(**overrides):
    values = dict(ip="", node="", sp="", ca="", xlsx="", remote_plan="",
                  user="root", pwd="")
    values.update(overrides)
    return SimpleNamespace(**values)


class TargetSelectionTest(unittest.TestCase):
    def test_no_remote_selector_is_local(self):
        with patch.dict(os.environ, {}, clear=True):
            targets = TargetContext(_empty_args()).get_run_targets("cpu_os")
        self.assertEqual(len(targets), 1)
        self.assertTrue(targets[0].is_local)
        self.assertEqual(targets[0].host, "127.0.0.1")
        self.assertEqual((targets[0].meta or {})["kind"], "cpu_os")

    def test_remote_selectors_are_recognised(self):
        for key, value in (("ip", "192.0.2.1"), ("node", "{s0:[c1:0]}"),
                           ("sp", "0"), ("ca", "1"), ("xlsx", "x.xlsx"),
                           ("remote_plan", "plan.json")):
            with self.subTest(key=key):
                self.assertTrue(has_remote_target_selection(_empty_args(**{key: value})))
        with patch.dict(os.environ, {"SPRINKLER_REMOTE_PLAN_B64": "e30="}, clear=True):
            self.assertTrue(has_remote_target_selection(_empty_args()))

    def test_remote_credentials_are_bound_per_target(self):
        args = _empty_args(ip="192.0.2.1,192.0.2.2", user="root,admin", pwd="p1,p2")
        with patch.dict(os.environ, {}, clear=True):
            targets = TargetContext(args).get_run_targets("cpu_os")
        self.assertEqual([target.host for target in targets], ["192.0.2.1", "192.0.2.2"])
        self.assertEqual([target.user for target in targets], ["root", "admin"])
        self.assertEqual([target.password for target in targets], ["p1", "p2"])
        self.assertFalse(any(target.is_local for target in targets))

    def test_response_cannot_fall_back_to_local(self):
        args = _empty_args(xlsx="/definitely/missing.xlsx")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(FileNotFoundError):
                TargetContext(args).get_run_targets("cpu_os")

    def test_feature_without_local_support_rejects_local(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "does not support local"):
                TargetContext(_empty_args()).get_run_targets("cpu_os", allow_local=False)


class RunRequestTest(unittest.TestCase):
    def test_request_normalises_targets(self):
        target = local_target("cpu_os")
        request = RunRequest(feature="x", targets=[target], options={"a": 1})
        self.assertEqual(request.targets, (target,))
        self.assertEqual(request.parallel, 8)

    def test_request_rejects_invalid_fields(self):
        target = local_target("cpu_os")
        for kwargs in ({"feature": ""}, {"targets": ()}, {"parallel": 0}):
            values = {"feature": "x", "targets": (target,)}
            values.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                RunRequest(**values)


class LocalExecutionTest(unittest.TestCase):
    def test_local_commands_use_unified_result_shape(self):
        request = RunRequest(feature="cpu_perf_query", targets=(local_target("cpu_os"),),
                             timeout=5)
        results = execute_commands(request, ["printf hello", "printf bad >&2; exit 7"])
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["stdout"], "hello")
        self.assertEqual(results[0]["backend"], "local")
        self.assertEqual((results[0]["kind"]), "cpu_os")
        self.assertFalse(results[1]["ok"])
        self.assertEqual(results[1]["rc"], 7)
        self.assertEqual(results[1]["error_type"], "command")
        self.assertEqual(results[1]["stderr"], "bad")

    def test_local_connector_rejects_remote_target(self):
        connector = LocalOSConnector(args=SimpleNamespace(timeout=5, connect_timeout=2))
        target = ConnectionTarget(name="remote", host="192.0.2.1")
        results = connector._run_commands(target, ["printf should-not-run"])
        self.assertEqual(results[0]["error_type"], "target")
        self.assertFalse(results[0]["ok"])

    def test_local_command_timeout_result(self):
        request = RunRequest(feature="x", targets=(local_target("cpu_os"),), timeout=1)
        results = execute_commands(request, ["sleep 2"])
        self.assertEqual(results[0]["error_type"], "timeout")
        self.assertEqual(results[0]["rc"], 255)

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

    def test_command_jobs_dispatch_per_target_commands(self):
        targets = tuple(local_target("cpu_os") for _ in range(2))
        request = RunRequest(feature="x", targets=targets, parallel=2)
        batches = execute_command_jobs(request, [
            (targets[0], ["printf first"]),
            (targets[1], ["printf second"]),
        ])
        self.assertEqual(len(batches), 2)
        self.assertEqual(batches[0][0]["stdout"], "first")
        self.assertEqual(batches[1][0]["stdout"], "second")

    def test_command_jobs_run_concurrently(self):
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

        targets = tuple(local_target("cpu_os") for _ in range(3))
        request = RunRequest(feature="x", targets=targets, parallel=3)
        jobs = [(target, ["check"]) for target in targets]
        with patch.object(LocalOSConnector, "_run_local_command", fake_run):
            batches = execute_command_jobs(request, jobs)
        self.assertEqual(state["peak"], 3)
        self.assertEqual(len(batches), 3)

    def test_mixed_local_and_remote_targets_are_rejected(self):
        request = RunRequest(
            feature="x", targets=(local_target("cpu_os"),
                                  ConnectionTarget(name="remote", host="192.0.2.1")))
        with self.assertRaisesRegex(ValueError, "mixed"):
            create_request_runner(request)


class FeatureRegistryTest(unittest.TestCase):
    def test_unknown_feature_returns_failed_result(self):
        result = run_feature(RunRequest(feature="missing", targets=(local_target("cpu_os"),)))
        self.assertFalse(result.ok)
        self.assertIn("unknown feature", result.errors[0])

    def test_cpu_perf_query_is_registered(self):
        features = {spec.name: spec for spec in list_features()}
        self.assertIn("cpu_perf_query", features)
        self.assertEqual(features["cpu_perf_query"].target_type, "cpu_os")
        self.assertTrue(features["cpu_perf_query"].supports_local)

    def test_migrated_features_have_lazy_import_entries(self):
        from sprinkler import execution

        expected = {
            "cpu_perf_query", "check_board_id", "flops",
            "npu_resource_check", "npu_resource_kill", "device_online",
            "cluster_eth",
            "config_hugepage",
            "stop_firewall",
            "cpu_os_connect",
            "cpu_bmc_connect", "cpu_1213_connect", "npu_bmc_connect",
            "npu_1213_connect", "sfu_bmc_connect", "sfu_com_connect",
            "roce_bmc_connect", "roce_com_connect", "smn_os_connect",
            "smn_bmc_connect", "5808_front_connect",
            "npu_os_connect",
            "cpu_1213_smn_connect", "npu_1213_smn_connect", "sfu_com_smn_connect",
            "cpu_bmc_smn_connect", "npu_bmc_smn_connect", "sfu_bmc_smn_connect",
            "check_version",
            "ssh_check",
            "ping_check",
            "npu_ip", "pairs",
            "execute_npu",
            "pn_check",
            "cluster_nopass",
            "no_pass",
            "urma_bandwidth", "urma_cmd",
        }
        self.assertLessEqual(expected, set(execution._FEATURE_MODULES))


if __name__ == "__main__":
    unittest.main()
