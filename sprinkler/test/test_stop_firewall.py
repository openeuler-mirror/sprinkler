import io
import os
import unittest
from unittest.mock import patch

from sprinkler.arguments import get_args_parser
from sprinkler.auto.health.stop_firewall import (
    _request_from_args,
    stop_firewall_check,
)
from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import RunRequest, run_feature

ACTIVE = "   Active: active (running)\n"
INACTIVE = "   Active: inactive (dead)\n"


def _status(stdout=INACTIVE, ok=True, rc=0):
    return {"ok": ok, "rc": rc, "stdout": stdout, "stderr": "", "error_type": ""}


def _request(stop=False):
    return RunRequest(feature="stop_firewall", targets=(local_target("cpu_os"),),
                      options={"stop": stop})


class StopFirewallTest(unittest.TestCase):
    def test_no_target_is_local(self):
        args = get_args_parser().parse_args(["-check-firewall"])
        with patch.dict(os.environ, {}, clear=True):
            request = _request_from_args(args)
        self.assertTrue(request.targets[0].is_local)
        self.assertFalse(request.options["stop"])

    def test_check_only_reports_active_service(self):
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   return_value=[_status(ACTIVE), _status(INACTIVE)]) as run:
            result = run_feature(_request())
        self.assertFalse(result.ok)
        self.assertEqual(run.call_count, 1)
        row = result.data["rows"][0]
        self.assertTrue(row["any_active"])
        self.assertEqual([s["enabled"] for s in row["services"]], [True, False])
        self.assertEqual(row["services"][0]["name"], "firewalld")

    def test_stop_request_runs_commands_and_rechecks(self):
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   return_value=[_status(ACTIVE), _status(INACTIVE)]) as run, \
             patch("sprinkler.auto.health.stop_firewall.execute_command_jobs",
                   side_effect=[
                       [[_status("", rc=0), _status("", rc=0), _status("", rc=0)]],
                       [[_status(INACTIVE), _status(INACTIVE)]],
                   ]) as jobs_run:
            result = run_feature(_request(stop=True))
        self.assertTrue(result.ok)
        row = result.data["rows"][0]
        self.assertTrue(row["stopped"])
        self.assertEqual(len(row["stop_results"]), 3)
        self.assertEqual(jobs_run.call_args_list[0].args[1][0][1], [
            "systemctl stop firewalld",
            "systemctl disable firewalld.service",
            "systemctl stop iptables.service",
        ])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(jobs_run.call_count, 2)

    def test_failed_stop_keeps_result_failed(self):
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   return_value=[_status(ACTIVE), _status(INACTIVE)]), \
             patch("sprinkler.auto.health.stop_firewall.execute_command_jobs",
                   side_effect=[
                       [[_status("", rc=1), _status("", rc=0), _status("", rc=0)]],
                       [[_status(ACTIVE), _status(INACTIVE)]],
                   ]):
            result = run_feature(_request(stop=True))
        self.assertFalse(result.ok)
        self.assertFalse(result.data["rows"][0]["stopped"])
        self.assertTrue(result.errors)

    def test_remote_stop_phase_uses_shared_command_jobs(self):
        targets = (
            ConnectionTarget(name="node-a", host="10.0.0.1", meta={"kind": "cpu_os"}),
            ConnectionTarget(name="node-b", host="10.0.0.2", meta={"kind": "cpu_os"}),
        )
        request = RunRequest(
            feature="stop_firewall", targets=targets, parallel=2,
            options={"stop": True})
        stop_batch = [_status("", rc=0), _status("", rc=0), _status("", rc=0)]
        after_batch = [_status(INACTIVE), _status(INACTIVE)]
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   return_value=[_status(ACTIVE), _status(INACTIVE),
                                 _status(ACTIVE), _status(INACTIVE)]), \
             patch("sprinkler.auto.health.stop_firewall.execute_command_jobs",
                   side_effect=[[stop_batch, stop_batch],
                                [after_batch, after_batch]]) as jobs_run:
            result = run_feature(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.data["rows"]), 2)
        self.assertEqual(
            [target.host for target, _commands in jobs_run.call_args_list[0].args[1]],
            ["10.0.0.1", "10.0.0.2"])

    def test_cli_prompts_and_stops(self):
        args = get_args_parser().parse_args(["-check-firewall"])
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   side_effect=[
                       [_status(ACTIVE), _status(INACTIVE)],
                       [_status(ACTIVE), _status(INACTIVE)],
                   ]) as run, \
             patch("sprinkler.auto.health.stop_firewall.execute_command_jobs",
                   side_effect=[
                       [[_status("", rc=0), _status("", rc=0), _status("", rc=0)]],
                       [[_status(INACTIVE), _status(INACTIVE)]],
                   ]) as jobs_run, \
             patch("sys.stdin", io.StringIO("y\n")), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(stop_firewall_check(args), 0)
        self.assertIn("执行成功: systemctl stop firewalld", output.getvalue())
        self.assertIn("防火墙已全部关闭", output.getvalue())
        self.assertEqual(run.call_count, 2)
        self.assertEqual(jobs_run.call_count, 2)

    def test_cli_declining_prompt_does_not_stop(self):
        args = get_args_parser().parse_args(["-check-firewall"])
        with patch.dict(os.environ, {"SPRINKLER_STDOUT_LOG_ONLY": "1"}, clear=True), \
             patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   return_value=[_status(ACTIVE), _status(INACTIVE)]) as run, \
             patch("sys.stdin", io.StringIO("n\n")), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(stop_firewall_check(args), 1)
        self.assertIn("用户选择不关闭防火墙", output.getvalue())
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
