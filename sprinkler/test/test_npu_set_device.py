import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sprinkler.auto.health import npu_set_device as npu


class _FakeProc:
    def __init__(self, rc):
        self._rc = rc

    def wait(self):
        return self._rc


def _fake_torch(device_count=2):
    torch = types.ModuleType("torch")
    torch.npu = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: device_count,
    )
    return torch


def _fake_torch_npu():
    return types.ModuleType("torch_npu")


def _args(**overrides):
    defaults = {
        "conda_env": "",
        "cann_path": "",
        "timeout": 30,
        "rank": "0-1",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class NpuSetDeviceCheckTest(unittest.TestCase):
    def _run_check(self, rc_by_device):
        popen_cmds = []

        def fake_popen(cmd, **kwargs):
            popen_cmds.append(cmd)
            device_id = int(cmd[cmd.index("--device") + 1])
            return _FakeProc(rc_by_device.get(device_id, 0))

        with patch.dict(sys.modules, {"torch": _fake_torch(),
                                      "torch_npu": _fake_torch_npu()}), \
                patch.object(npu.subprocess, "Popen", side_effect=fake_popen), \
                patch.object(npu.signal, "signal"), \
                patch.dict(os.environ, {npu.RESULT_LOG_ENV: ""}):
            rc = npu._run_set_device_check(_args())
        return rc, popen_cmds

    def test_all_devices_pass_returns_zero(self):
        rc, cmds = self._run_check({})
        self.assertEqual(rc, 0)
        self.assertEqual(len(cmds), 2)
        self.assertEqual(cmds[0][:4], [sys.executable, "-m", npu.MODULE_NAME, "--device"])

    def test_one_device_fail_returns_one(self):
        rc, _ = self._run_check({1: 1})
        self.assertEqual(rc, 1)

    def test_resolve_ranks_rejects_invalid_token(self):
        ranks, spec = npu._resolve_ranks(_args(rank="0,x"))
        self.assertIsNone(ranks)
        self.assertEqual(spec, "0,x")

    def test_child_script_contains_rank_and_timeout(self):
        script = npu._child_script("", "", sys.executable,
                                   rank_spec="0-3", timeout=45)
        self.assertIn("--rank 0-3", script)
        self.assertIn("--timeout 45", script)
        self.assertIn(f"exec \"$python_exe\" -m {npu.MODULE_NAME}", script)

    def test_child_script_sources_cann_without_set_e_abort(self):
        script = npu._child_script("", "/opt/cann/set_env.sh", sys.executable,
                                   rank_spec="0-1", timeout=30)
        source_line = ". /opt/cann/set_env.sh >/dev/null 2>&1 || true"
        self.assertIn(source_line, script)
        lines = script.splitlines()
        index = lines.index(source_line)
        self.assertEqual(lines[index - 1], "set +e")
        self.assertEqual(lines[index + 1], "set -e")


if __name__ == "__main__":
    unittest.main()
