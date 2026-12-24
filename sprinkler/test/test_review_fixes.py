"""Regression tests for the remaining review-comment fixes."""

import base64
import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.core import runner as urma_runner
from sprinkler.auto.bandwidth.planning import eid_pairs
from sprinkler.auto.bandwidth.planning import ping_check as ping_check_module
from sprinkler.auto.bandwidth.urma import physical_port
from sprinkler.auto.base import no_pass as no_pass_module
from sprinkler.auto.health import flops as flops_module
from sprinkler.auto.health import stop_firewall as stop_firewall_module
from sprinkler.checker.serdes import pn as pn_module
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, RunResult, get_feature, run_feature
from sprinkler.mcp_adapter import request_from_tool_arguments


class PnRemoteFailureTest(unittest.TestCase):
    def _request(self, rank="0"):
        target = ConnectionTarget(name="node-a", host="192.0.2.10",
                                  meta={"kind": "cpu_os"})
        return RunRequest(
            feature="pn_check", targets=(target,), options={
                "rank": rank, "udie": 0, "port_mode": "x2", "pn_ports": "0"},
            timeout=77)

    def _log(self):
        log = MagicMock()
        log.fail_error.return_value = 2
        return log

    def test_runner_construction_failure_returns_run_result(self):
        log = self._log()
        with patch.object(pn_module, "PnCheckRunner",
                          side_effect=ValueError("bad runner")):
            result = pn_module._run_remote_request(self._request(), run_log=log)
        self.assertIsInstance(result, RunResult)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["rc"], 2)
        self.assertIn("bad runner", result.errors[0])

    def test_planning_failure_returns_run_result(self):
        log = self._log()
        with patch.object(pn_module, "parse_range",
                          side_effect=ValueError("bad range")):
            result = pn_module._run_remote_request(self._request(), run_log=log)
        self.assertIsInstance(result, RunResult)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["rc"], 2)
        self.assertIn("bad range", result.errors[0])


class PhysicalPortExplicitOptionTest(unittest.TestCase):
    def test_request_explicit_marker_wins_over_sys_argv(self):
        with patch("sys.argv", ["sprinkler"]):
            self.assertTrue(physical_port._has_explicit_macros(
                SimpleNamespace(_macros_explicit=True)))
            self.assertFalse(physical_port._has_explicit_macros(
                SimpleNamespace(_macros_explicit=False)))
            self.assertTrue(physical_port._has_explicit_udie(
                SimpleNamespace(_udie_explicit=True)))

    def test_urma_settings_marks_options_from_request(self):
        request = RunRequest(feature="urma_bandwidth",
                             targets=(local_target("cpu_os"),),
                             options={"udie": 1})
        settings = urma_runner._urma_settings(request)
        self.assertTrue(settings._udie_explicit)
        self.assertFalse(settings._macros_explicit)

    def test_cli_defaults_are_not_marked_explicit(self):
        args = get_args_parser().parse_args([])
        with patch("sys.argv", ["sprinkler"]):
            request = urma_runner._request_from_args(args, "urma_bandwidth")
        self.assertNotIn("macros", request.options)
        self.assertNotIn("udie", request.options)

        args = get_args_parser().parse_args(["-macros", "4-5", "-udie", "1"])
        with patch("sys.argv",
                   ["sprinkler", "-macros", "4-5", "-udie", "1"]):
            request = urma_runner._request_from_args(args, "urma_bandwidth")
        self.assertEqual(request.options["macros"], "4-5")
        self.assertEqual(request.options["udie"], 1)


class NoPassRoundTwoTest(unittest.TestCase):
    def test_sshd_reload_is_in_root_script(self):
        captured = {}

        def fake_exec(client, command, input_text, timeout=30):
            captured.update(command=command, input_text=input_text)
            return 0, "", ""

        with patch.object(no_pass_module, "_paramiko_exec_input",
                          side_effect=fake_exec), \
                patch.object(no_pass_module, "_paramiko_exec") as paramiko_exec:
            with redirect_stdout(io.StringIO()):
                ok = no_pass_module._remote_setup_npu_key(
                    None, "npu4", "2001:db8::1", "2001:db8::2",
                    "HwHiAiUser", "rootpw", "ssh-ed25519 AAAA key",
                    "/tmp/askpass.sh")
        self.assertTrue(ok)
        paramiko_exec.assert_not_called()
        encoded = captured["input_text"].split("printf %s ", 1)[1].split(" |", 1)[0]
        script = base64.b64decode(encoded).decode()
        self.assertIn("su - root", captured["input_text"])
        self.assertIn("systemctl reload", script)
        self.assertIn("sshd -T", script)
        self.assertIn("kill -HUP", script)
        self.assertNotIn("pkill -HUP sshd", script)

    def test_request_uses_no_pass_check_result(self):
        request = RunRequest(feature="no_pass",
                             targets=(local_target("cpu_os"),))
        with patch.object(no_pass_module, "no_pass_check",
                          return_value=(False, ["boom"])):
            result = no_pass_module._no_pass_request(request)
        self.assertFalse(result.ok)
        self.assertEqual(result.errors, ["boom"])
        with patch.object(no_pass_module, "no_pass_check",
                          return_value=(True, [])):
            result = no_pass_module._no_pass_request(request)
        self.assertTrue(result.ok)

    def test_no_pass_check_missing_password_is_failure(self):
        args = SimpleNamespace(hwpw="", rtpw="", showpw=False)
        with patch.object(no_pass_module, "_load_shared_no_pass_credentials",
                          return_value=(Path("/tmp/x"), "", "")):
            with redirect_stdout(io.StringIO()):
                ok, errors = no_pass_module.no_pass_check(args)
        self.assertFalse(ok)
        self.assertTrue(errors)


class FlopsTimeoutTest(unittest.TestCase):
    def test_feature_and_mcp_default_to_660_seconds(self):
        self.assertEqual(get_feature("flops").default_timeout, 660)
        self.assertEqual(request_from_tool_arguments("flops", {}).timeout, 660)

    def test_cli_explicit_timeout_still_wins(self):
        with patch("sys.argv",
                   ["sprinkler", "-flops", "-timeout", "50"]):
            args = get_args_parser().parse_args(["-flops", "-timeout", "50"])
            request = flops_module._request_from_args(args)
        self.assertEqual(request.timeout, 50)


class PingCheckCliErrorTest(unittest.TestCase):
    def test_partial_plan_failure_is_reported_and_nonzero(self):
        args = SimpleNamespace(check_id="ping_check", show_output=False,
                               log_root="/tmp/x", parallel=1, timeout=60,
                               connect_timeout=4)
        request = RunRequest(feature="ping_check",
                             targets=(local_target("cpu_os"),),
                             options={"rank": "0", "mode": "h2d"})
        result = RunResult(
            feature="ping_check", ok=False, errors=["bad target"],
            targets=[{"ok": True, "target": "NPU0", "host": "x",
                      "kind": "intra_h2d", "link": "topo",
                      "client_rank": 0, "server_rank": 0,
                      "reason": "ready", "cmd": "ping", "elapsed": 0.1}])
        with patch.object(ping_check_module, "_request_from_args",
                          return_value=request), \
                patch.object(ping_check_module, "run_feature",
                             return_value=result), \
                patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = ping_check_module.ping_check_execute(args)
        self.assertEqual(rc, 1)
        self.assertIn("bad target", out.getvalue())


class UrmaRunnerErrorTest(unittest.TestCase):
    def test_target_error_with_successful_results_returns_nonzero(self):
        request = RunRequest(feature="urma_bandwidth",
                             targets=(local_target("cpu_os"),),
                             options={"mode": "h2d", "rank": "4"})
        fake_log = MagicMock()
        fake_log.finish_results.return_value = 0
        result = RunResult(
            feature="urma_bandwidth", ok=False, errors=["target-x: boom"],
            targets=[{"ok": True}], data={"rc": 1})
        with patch.object(urma_runner, "RunLog", return_value=fake_log), \
                patch.object(urma_runner, "_request_from_args",
                             return_value=request), \
                patch.object(urma_runner, "run_feature",
                             return_value=result), \
                patch("sprinkler.auto.bandwidth.urma.results."
                      "bw_display_unit_for_args", return_value="GB/s"):
            rc = urma_runner.urma_bandwidth_execute(SimpleNamespace())
        self.assertEqual(rc, 1)
        fake_log.fail.assert_called_with("target-x: boom")


class EidPairsErrorTest(unittest.TestCase):
    def test_remote_errors_keep_failed_pair_errors(self):
        bad = ConnectionTarget(name="bad", host="10.0.0.1",
                               meta={"kind": "cpu_os"})
        good = ConnectionTarget(name="good", host="10.0.0.2",
                                meta={"kind": "cpu_os"})
        request = RunRequest(feature="pairs", targets=(bad, good),
                             options={"mode": "h2d", "rank": "4"},
                             parallel=2)

        class FakePlan:
            def plan(self):
                return None, [4], [{"ok": False, "kind": "intra_h2d",
                                    "reason": "eid missing"}]

        def fake_collect(target, connection_args):
            if target.host == bad.host:
                raise RuntimeError("snap boom")
            return SimpleNamespace()

        with patch.object(eid_pairs, "collect_target_snapshot",
                          side_effect=fake_collect), \
                patch.object(eid_pairs.EidPairPlanContext, "from_snapshot",
                             return_value=FakePlan()), \
                patch.object(eid_pairs, "_format_eid_pairs",
                             side_effect=lambda values: values):
            result = eid_pairs._run_eid_pairs_remote_control(
                request, None, {"mode": "h2d", "rank": "4"})
        self.assertFalse(result.ok)
        self.assertTrue(any("snap boom" in error for error in result.errors))
        self.assertTrue(any("eid missing" in error for error in result.errors))

    def test_cli_prints_errors_when_data_is_present(self):
        args = SimpleNamespace(check_id="eid_pairs", show_output=False,
                               log_root="/tmp/x")
        request = RunRequest(feature="pairs",
                             targets=(local_target("cpu_os"),))
        result = RunResult(feature="pairs", ok=False,
                           errors=["bad target"],
                           data={"ranks": [], "pairs": []})
        with patch.object(eid_pairs, "_request_from_args",
                          return_value=request), \
                patch.object(eid_pairs, "run_feature",
                             return_value=result), \
                patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = eid_pairs._eid_pairs_execute(args, "pairs")
        self.assertEqual(rc, 1)
        self.assertIn("bad target", out.getvalue())


class StopFirewallCliTest(unittest.TestCase):
    def test_unknown_status_exits_nonzero(self):
        args = SimpleNamespace(check_id="firewall", show_output=False,
                               log_root="/tmp/x", parallel=1, timeout=60,
                               connect_timeout=4, stop=False)
        request = RunRequest(feature="stop_firewall",
                             targets=(local_target("cpu_os"),),
                             options={"stop": False})
        row = {"node": "localhost", "services": [
            {"name": "firewalld", "enabled": False, "unknown": True,
             "detail": "exit code: 255"}],
            "any_active": False, "all_inactive": False, "stop_results": [],
            "after": [], "stopped": False, "ok": False}
        result = RunResult(feature="stop_firewall", ok=False,
                           data={"rows": [row]}, errors=["query failed"])
        with patch.object(stop_firewall_module, "RunLog",
                          return_value=MagicMock()), \
                patch.object(stop_firewall_module, "_request_from_args",
                             return_value=request), \
                patch.object(stop_firewall_module, "run_feature",
                             return_value=result):
            rc = stop_firewall_module.stop_firewall_check(args)
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
