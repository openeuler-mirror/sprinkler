import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import sprinkler.execution as execution
from sprinkler.concurrency import current_parallel, parallel_scope, run_parallel
from sprinkler.connect.targets import local_target
from sprinkler.execution import FeatureSpec, RunRequest, RunResult, run_feature


class ConcurrencyTest(unittest.TestCase):
    def test_run_parallel_preserves_order_and_runs_concurrently(self):
        barrier = threading.Barrier(3)

        def work(value):
            barrier.wait(timeout=2)
            return value * 2

        self.assertEqual(run_parallel([1, 2, 3], work, workers=3), [2, 4, 6])

    def test_scope_caps_explicit_workers(self):
        state = {"active": 0, "peak": 0}
        lock = threading.Lock()

        def work(value):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.05)
            with lock:
                state["active"] -= 1
            return value

        with parallel_scope(2):
            results = run_parallel(range(6), work, workers=5)
        self.assertEqual(results, list(range(6)))
        self.assertEqual(state["peak"], 2)

    def test_scope_propagates_into_workers_and_resets(self):
        with parallel_scope(2):
            results = run_parallel(range(4), lambda _: current_parallel())
        self.assertEqual(results, [2, 2, 2, 2])
        self.assertEqual(current_parallel(), 8)
        with self.assertRaises(RuntimeError):
            with parallel_scope(2):
                raise RuntimeError("boom")
        self.assertEqual(current_parallel(), 8)

    def test_run_feature_establishes_request_scope(self):
        captured = {}

        def handler(request, run_log=None):
            captured["parallel"] = current_parallel()
            return RunResult(feature=request.feature, ok=True)

        spec = FeatureSpec(
            name="scope_test", handler=handler, target_type="cpu_os",
            supports_local=True, connection_type="ssh_os")
        request = RunRequest(
            feature="scope_test", targets=(local_target("cpu_os"),), parallel=3)
        with patch.object(execution, "get_feature", return_value=spec):
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(captured["parallel"], 3)
        self.assertEqual(current_parallel(), 8)

    def test_thread_pool_executor_only_used_by_shared_helper(self):
        root = Path(__file__).resolve().parents[1]
        offenders = [
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if "test" not in path.parts
            and path.name != "concurrency.py"
            and "ThreadPoolExecutor" in path.read_text(encoding="utf-8-sig")
        ]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
