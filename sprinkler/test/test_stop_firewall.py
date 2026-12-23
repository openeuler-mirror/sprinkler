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


if __name__ == "__main__":
    unittest.main()
