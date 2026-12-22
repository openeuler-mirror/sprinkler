"""ssh_probe 的单元测试。"""

import unittest
from types import SimpleNamespace
from unittest import mock

from sprinkler.utils import ssh_probe as sp


def _fake_probe(results_by_call):
    """构造 probe_many 的替身：第 N 次调用返回 results_by_call[N]。"""
    calls = {"n": 0}

    def _probe_many(aliases, timeout=sp.DEFAULT_PROBE_TIMEOUT, workers=sp.DEFAULT_PROBE_WORKERS):
        idx = min(calls["n"], len(results_by_call) - 1)
        calls["n"] += 1
        mapping = results_by_call[idx]
        if callable(mapping):
            return [(a, *mapping(a)) for a in aliases]
        return [mapping[a] for a in aliases]

    _probe_many.calls = calls
    return _probe_many


def _silent(line):
    """吞掉报告输出，保持测试安静。"""
    return None


class DecoratorPolicyTest(unittest.TestCase):
    def test_all_ok_runs_body(self):
        ran = []

        @sp.ssh_probe(aliases=["npu0", "npu1"], out=_silent)
        def feature(args):
            ran.append(1)
            return "done"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", True, ""), "npu1": ("npu1", True, "")}])):
            self.assertEqual(feature(SimpleNamespace()), "done")
        self.assertEqual(ran, [1])

    def test_failure_raises_with_alias_in_message(self):
        @sp.ssh_probe(aliases=["npu0"], policy="raise", out=_silent)
        def feature(args):
            return "should not run"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", False, "Permission denied (publickey)")}])):
            with self.assertRaises(RuntimeError) as ctx:
                feature(SimpleNamespace())
        self.assertIn("npu0", str(ctx.exception))
        self.assertIn("免密未就绪", str(ctx.exception))

    def test_warn_policy_continues(self):
        @sp.ssh_probe(aliases=["npu0"], policy="warn", out=_silent)
        def feature(args):
            return "continued"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", False, "denied")}])):
            self.assertEqual(feature(SimpleNamespace()), "continued")

    def test_skip_policy_returns_default_without_running(self):
        ran = []

        @sp.ssh_probe(aliases=["npu0"], policy="skip", default="SKIPPED", out=_silent)
        def feature(args):
            ran.append(1)
            return "body"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", False, "denied")}])):
            self.assertEqual(feature(SimpleNamespace()), "SKIPPED")
        self.assertEqual(ran, [], "skip 策略不应执行函数体")

    def test_partial_allowed_by_force_flag(self):
        @sp.ssh_probe(aliases=["npu0", "npu1"], policy="raise", out=_silent)
        def feature(args):
            return "partial-ok"

        probe = _fake_probe([{"npu0": ("npu0", True, ""),
                              "npu1": ("npu1", False, "denied")}])
        with mock.patch.object(sp, "probe_many", probe):
            self.assertEqual(feature(SimpleNamespace(force=True)), "partial-ok")

    def test_partial_allowed_by_allow_partial(self):
        @sp.ssh_probe(aliases=["npu0", "npu1"], policy="raise",
                      allow_partial=True, out=_silent)
        def feature(args):
            return "partial-ok"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", True, ""), "npu1": ("npu1", False, "denied")}])):
            self.assertEqual(feature(SimpleNamespace()), "partial-ok")

    def test_partial_without_force_still_raises(self):
        @sp.ssh_probe(aliases=["npu0", "npu1"], policy="raise", out=_silent)
        def feature(args):
            return "nope"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", True, ""), "npu1": ("npu1", False, "denied")}])):
            with self.assertRaises(RuntimeError):
                feature(SimpleNamespace(force=False))


class ReconfigureTest(unittest.TestCase):
    def test_reconfigure_runs_once_then_succeeds(self):
        called = []

        def reconfigure(args):
            called.append(1)
            return True

        @sp.ssh_probe(aliases=["npu0"], policy="raise",
                      reconfigure=reconfigure, out=_silent)
        def feature(args):
            return "fixed"

        probe = _fake_probe([
            {"npu0": ("npu0", False, "denied")},   # 第一次：失败
            {"npu0": ("npu0", True, "")},          # 配置后：成功
        ])
        with mock.patch.object(sp, "probe_many", probe):
            self.assertEqual(feature(SimpleNamespace()), "fixed")
        self.assertEqual(called, [1], "reconfigure 只应执行一次")
        self.assertEqual(probe.calls["n"], 2, "应探测两次（配置前后各一次）")

    def test_reconfigure_returning_false_stops_retry(self):
        def reconfigure(args):
            return False  # 用户在交互询问里选了 N

        @sp.ssh_probe(aliases=["npu0"], policy="raise",
                      reconfigure=reconfigure, out=_silent)
        def feature(args):
            return "unreachable"

        probe = _fake_probe([{"npu0": ("npu0", False, "denied")}])
        with mock.patch.object(sp, "probe_many", probe):
            with self.assertRaises(RuntimeError):
                feature(SimpleNamespace())
        self.assertEqual(probe.calls["n"], 1, "拒绝修复后不应再探测")

    def test_reconfigure_raising_does_not_mask_failure(self):
        def reconfigure(args):
            raise OSError("boom")

        @sp.ssh_probe(aliases=["npu0"], policy="raise",
                      reconfigure=reconfigure, out=_silent)
        def feature(args):
            return "never"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", False, "denied")}])):
            with self.assertRaises(RuntimeError):
                feature(SimpleNamespace())


class InjectionAndCachingTest(unittest.TestCase):
    def test_results_injected_when_requested(self):
        seen = {}

        @sp.ssh_probe(aliases=["npu0"], pass_results=True, out=_silent)
        def feature(args, probe_results=None):
            seen["results"] = probe_results
            return "ok"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", True, "")}])):
            feature(SimpleNamespace())
        self.assertEqual(seen["results"], [("npu0", True, "")])

    def test_results_not_injected_when_signature_lacks_kwarg(self):
        @sp.ssh_probe(aliases=["npu0"], pass_results=True, out=_silent)
        def feature(args):
            return "ok"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", True, "")}])):
            self.assertEqual(feature(SimpleNamespace()), "ok")

    def test_once_probes_only_first_call(self):
        @sp.ssh_probe(aliases=["npu0"], once=True, out=_silent)
        def feature(args):
            return "ok"

        probe = _fake_probe([{"npu0": ("npu0", True, "")}])
        with mock.patch.object(sp, "probe_many", probe):
            feature(SimpleNamespace())
            feature(SimpleNamespace())
        self.assertEqual(probe.calls["n"], 1, "once=True 时只探测第一次")

    def test_callable_aliases_resolved_per_call(self):
        @sp.ssh_probe(aliases=lambda: ["npu0"], out=_silent)
        def feature(args):
            return "ok"

        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", True, "")}])) as probe:
            feature(SimpleNamespace())
            feature(SimpleNamespace())
        self.assertEqual(probe.calls["n"], 2)

    def test_default_aliases_none_uses_provider(self):
        @sp.ssh_probe(aliases=None, out=_silent)
        def feature(args):
            return "ok"

        probe = _fake_probe([lambda a: (True, "")])
        with mock.patch.object(sp, "default_npu_aliases", return_value=["npu0", "npu7"]), \
                mock.patch.object(sp, "probe_many", probe):
            feature(SimpleNamespace())
        self.assertEqual(probe.calls["n"], 1)


class BadArgumentsTest(unittest.TestCase):
    def test_unknown_policy_rejected(self):
        with self.assertRaises(ValueError):
            sp.ssh_probe(aliases=["npu0"], policy="explode")


class ProbeClassificationTest(unittest.TestCase):
    def _run(self, returncode=0, stderr="", stdout="", exc=None):
        done = mock.Mock(returncode=returncode, stderr=stderr, stdout=stdout)
        target = mock.patch.object(sp.subprocess, "run",
                                   side_effect=exc if exc else None,
                                   return_value=None if exc else done)
        return target

    def test_ok(self):
        with self._run(returncode=0):
            ok, reason, etype = sp.probe_ssh_detailed("npu0")
        self.assertTrue(ok)
        self.assertEqual((reason, etype), ("", sp.ERR_NONE))

    def test_auth_denied(self):
        with self._run(returncode=255, stderr="Permission denied (publickey)"):
            ok, reason, etype = sp.probe_ssh_detailed("npu0")
        self.assertFalse(ok)
        self.assertEqual(etype, sp.ERR_AUTH)

    def test_alias_missing_is_config(self):
        with self._run(returncode=255, stderr="Could not resolve hostname npu9"):
            ok, _reason, etype = sp.probe_ssh_detailed("npu9")
        self.assertFalse(ok)
        self.assertEqual(etype, sp.ERR_CONFIG)

    def test_timeout(self):
        with self._run(exc=sp.subprocess.TimeoutExpired("ssh", 7)):
            ok, reason, etype = sp.probe_ssh_detailed("npu0", timeout=5)
        self.assertFalse(ok)
        self.assertEqual(etype, sp.ERR_TIMEOUT)
        self.assertIn("超时", reason)

    def test_missing_ssh_binary(self):
        with self._run(exc=FileNotFoundError()):
            ok, reason, etype = sp.probe_ssh_detailed("npu0")
        self.assertFalse(ok)
        self.assertEqual(etype, sp.ERR_DEPENDENCY)
        self.assertIn("ssh", reason)

    def test_probe_ssh_keeps_two_tuple_contract(self):
        with self._run(returncode=0):
            self.assertEqual(sp.probe_ssh("npu0"), (True, ""))


class ReportTest(unittest.TestCase):
    def test_report_lists_failures_and_hint(self):
        lines = []
        failed = sp.report_probe_results(
            [("npu0", True, ""), ("npu1", False, "denied")],
            subject="NPU", hint="请执行 -no-pass", out=lines.append)
        self.assertEqual([f[0] for f in failed], ["npu1"])
        text = "\n".join(lines)
        self.assertIn("npu1: denied", text)
        self.assertIn("请执行 -no-pass", text)
        self.assertIn("1/2", text)

    def test_report_all_ok_returns_empty(self):
        lines = []
        failed = sp.report_probe_results([("npu0", True, "")], out=lines.append)
        self.assertEqual(failed, [])
        self.assertIn("通过", "\n".join(lines))


class EnsureSshTest(unittest.TestCase):
    def test_empty_targets_is_ok(self):
        ok, results = sp.ensure_ssh([], report=False)
        self.assertTrue(ok)
        self.assertEqual(results, [])

    def test_failure_reports_and_returns_results(self):
        lines = []
        with mock.patch.object(sp, "probe_many", _fake_probe([
                {"npu0": ("npu0", False, "denied")}])):
            ok, results = sp.ensure_ssh(["npu0"], out=lines.append)
        self.assertFalse(ok)
        self.assertEqual(results, [("npu0", False, "denied")])
        self.assertTrue(lines)


class ForceOnceCacheTest(unittest.TestCase):
    """-force 部分就绪时 once 缓存。"""

    def test_forced_partial_caches_after_first_call(self):
        probe = _fake_probe([{"npu0": ("npu0", True, ""), "npu1": ("npu1", False, "denied")}])
        ran = []

        @sp.ssh_probe(aliases=["npu0", "npu1"], policy="raise", once=True,
                      allow_partial=True, out=_silent)
        def feature(args):
            ran.append(1)
            return "ok"

        with mock.patch.object(sp, "probe_many", probe):
            self.assertEqual(feature(SimpleNamespace()), "ok")
            self.assertEqual(feature(SimpleNamespace()), "ok")
        self.assertEqual(probe.calls["n"], 1, "第二次调用应命中 once 缓存，不再探测")
        self.assertEqual(ran, [1, 1])

    def test_cached_results_injected_on_second_call(self):
        probe = _fake_probe([{"npu0": ("npu0", True, "")}])
        seen = []

        @sp.ssh_probe(aliases=["npu0"], once=True, pass_results=True, out=_silent)
        def feature(args, probe_results=None):
            seen.append(list(probe_results or []))
            return "ok"

        with mock.patch.object(sp, "probe_many", probe):
            feature(SimpleNamespace())
            feature(SimpleNamespace())
        self.assertEqual(seen[0], [("npu0", True, "")])
        self.assertEqual(seen[1], [("npu0", True, "")], "缓存命中时也应注入上次结果")


if __name__ == "__main__":
    unittest.main(verbosity=2)
