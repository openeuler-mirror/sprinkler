import unittest
from unittest.mock import patch

from sprinkler.connect.targets import local_target
from sprinkler.execution import RunRequest, run_feature

ACTIVE = "   Active: active (running)\n"
INACTIVE = "   Active: inactive (dead)\n"


def _status(stdout=INACTIVE, ok=True, rc=0):
    return {"ok": ok, "rc": rc, "stdout": stdout, "stderr": "", "error_type": ""}


def _request(stop=False):
    return RunRequest(feature="stop_firewall", targets=(local_target("cpu_os"),),
                      options={"stop": stop})


class StopFirewallTest(unittest.TestCase):
    def test_check_only_reports_active_service(self):
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   return_value=[_status(ACTIVE), _status(INACTIVE)]) as run:
            result = run_feature(_request())
        self.assertFalse(result.ok)
        self.assertEqual(run.call_count, 1)
        self.assertTrue(result.data["rows"][0]["any_active"])

    def test_stop_request_runs_commands_and_rechecks(self):
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   side_effect=[
                       [_status(ACTIVE), _status(INACTIVE)],
                       [_status("", rc=0), _status("", rc=0), _status("", rc=0)],
                       [_status(INACTIVE), _status(INACTIVE)],
                   ]) as run:
            result = run_feature(_request(stop=True))
        self.assertTrue(result.ok)
        row = result.data["rows"][0]
        self.assertTrue(row["stopped"])
        self.assertEqual(len(row["stop_results"]), 3)
        self.assertEqual(run.call_count, 3)

    def test_status_query_failure_is_unknown_not_inactive(self):
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   return_value=[_status(stdout="", ok=False, rc=255),
                                 _status(INACTIVE)]):
            result = run_feature(_request())
        row = result.data["rows"][0]
        self.assertFalse(result.ok)
        self.assertFalse(row["all_inactive"])
        self.assertFalse(row["any_active"])
        self.assertTrue(row["services"][0]["unknown"])
        self.assertTrue(any("防火墙状态查询失败" in error for error in result.errors))

    def test_failed_stop_command_fails_even_if_recheck_is_inactive(self):
        with patch("sprinkler.auto.health.stop_firewall.execute_commands",
                   side_effect=[
                       [_status(ACTIVE), _status(INACTIVE)],
                       [_status("", ok=False, rc=1), _status("", rc=0),
                        _status("", rc=0)],
                       [_status(INACTIVE), _status(INACTIVE)],
                   ]):
            result = run_feature(_request(stop=True))
        row = result.data["rows"][0]
        self.assertFalse(result.ok)
        self.assertFalse(row["ok"])
        self.assertTrue(row["stopped"])
        self.assertFalse(row["stop_results"][0]["ok"])
        self.assertTrue(any("systemctl stop firewalld" in error
                            for error in result.errors))


if __name__ == "__main__":
    unittest.main()
