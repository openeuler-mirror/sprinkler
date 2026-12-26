"""Unit tests for sprinkler.auto.bandwidth.svm.

Covers the svm_bandwidth(args) entry (runner), path resolution (binary),
local scheduling/execution and cross-board execution:

  - local svm_path / cann_path existence checks (early return)
  - non cross-board (local) run: command building, subprocess execution,
    "St pass" counting and summary output
  - cross-board run: target resolution, remote file existence checks
    (fail-fast and all-ok paths), source-side server execution,
    destination-side client dispatch, result collection and summary output

All SSH / subprocess / multiprocessing dependencies are mocked so the tests
run on a dev machine without real NPU / network hardware.
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from sprinkler.auto.bandwidth.svm import svm_bandwidth
from sprinkler.auto.bandwidth.svm.binary import SVM_BINARY_NAME
from sprinkler.auto.bandwidth.svm.commands import (
    PAIR_LOG_END,
    PAIR_LOG_MARKER,
    pair_log_name,
)
from sprinkler.auto.bandwidth.svm.multi import card_groups as build_card_groups
from sprinkler.auto.bandwidth.svm.report import (
    REPORT_FILENAME,
    build_os_mesh_matrix,
    write_os_mesh_report,
)
from sprinkler.auto.bandwidth.svm.runner import _is_multi_machine

MULTI_MODULE = "sprinkler.auto.bandwidth.svm.multi"
OS_MESH_MODULE = "sprinkler.auto.bandwidth.svm.os_mesh"


def server_ready_lines(device_num, failed=()):
    """Server stdout lines that mark each device ready (or failed to start)."""
    lines = []
    for device in range(device_num):
        if device in failed:
            lines.append(f"Open device app fail. (devid={device})\n")
        else:
            lines.append(f"[INFO] 等待客户端连接.(源侧devid={device})\n")
    return lines


def make_svm_args(**overrides):
    """Build a SimpleNamespace with every attribute svm_bandwidth accesses."""
    defaults = dict(
        svm_path="/usr/local/bin/st_svm",
        cann_path="/etc/set_env.sh",
        node="",          # empty -> not cross-board
        ip="",
        sp="",
        ca="",
        user="root",
        pwd="",
        xlsx=None,
        log_root=tempfile.mkdtemp(prefix="svm-test-"),
        check_id="svm_test",
        show_output=False,
        pair_spec="",
        cycles="10",
        port="52000",
        device_num=2,
        ipc_size="1024",
        incrememt_size="1",
        op_size="8",
        dst_open_num="7",
        pg_type="3",
        svm_mode="mode2",
        single=False,
        svm_timeout=0,
    )
    defaults.update(overrides)
    return types.SimpleNamespace(**defaults)


class SvmBandwidthStdoutTest(unittest.TestCase):
    """Shared stdout capture for svm_bandwidth fixtures."""

    def setUp(self):
        self.buffer = io.StringIO()
        self.ctx = contextlib.redirect_stdout(self.buffer)
        self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)

    @contextlib.contextmanager
    def patch_isfile(self, existing):
        normalized = {os.path.abspath(path) for path in existing}
        with mock.patch("os.path.isfile",
                        side_effect=lambda p: os.path.abspath(p) in normalized), \
             mock.patch("os.access",
                        side_effect=lambda p, mode: os.path.abspath(p) in normalized):
            yield


class SvmBandwidthFileCheckTest(SvmBandwidthStdoutTest):
    """Local file existence guards at the top of svm_bandwidth (L38-44)."""

    def test_svm_path_missing_prints_error_and_aborts(self):
        svm_path = "/no/such/svm"
        args = make_svm_args(svm_path=svm_path)
        with self.patch_isfile({}), \
             mock.patch("subprocess.Popen") as popen, \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext") as tctx:
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("svm_path 文件不存在", output)
        self.assertIn(os.path.abspath(svm_path), output)
        popen.assert_not_called()
        tctx.assert_not_called()

    def test_cann_path_missing_prints_error_and_aborts(self):
        svm_path = "/usr/local/bin/st_svm"
        cann_path = "/no/such/cann"
        args = make_svm_args(svm_path=svm_path, cann_path=cann_path)
        with self.patch_isfile({svm_path}), \
             mock.patch("subprocess.Popen") as popen:
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("cann source 文件不存在", output)
        self.assertIn(os.path.abspath(cann_path), output)
        popen.assert_not_called()


class SvmBandwidthLocalModeTest(SvmBandwidthStdoutTest):
    """Non cross-board branch: build command, run subprocess, count pass."""

    def _run_local(self, stdout_lines, **args_overrides):
        proc = mock.MagicMock()
        proc.stdout = list(stdout_lines)
        proc.wait.return_value = 0
        args = make_svm_args(**args_overrides)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc) as popen, \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext") as tctx:
            svm_bandwidth(args)
        return popen, tctx

    def test_local_mode_builds_command_and_runs_subprocess(self):
        stdout_lines = ["head St pass\n", "tail St pass done\n",
                        "test_success.\n", "test_success.\n", "clean\n"]
        popen, tctx = self._run_local(
            stdout_lines,
            node="", xlsx=None,
            svm_path="/opt/svm/st_svm", cann_path="/opt/cann/env.sh",
            device_num=2, ipc_size="2048", pg_type="5", dst_open_num="9",
        )
        output = self.buffer.getvalue()

        # subprocess called exactly once with a shell command
        popen.assert_called_once()
        cmd = popen.call_args.args[0]
        self.assertIn("st_svm_p2p_test_009", cmd)
        self.assertIn(os.path.abspath("/opt/svm/st_svm"), cmd)
        self.assertIn("9999 9 0 10", cmd)          # cycles=10 embedded
        # default mode2: one wait per round (2 cards -> 1 pair per round)
        self.assertIn("st_svm_p2p_test_009 0 1 9 2048 5", cmd)
        self.assertIn("st_svm_p2p_test_009 1 0 9 2048 5", cmd)
        self.assertEqual(cmd.count("wait"), 2)
        self.assertNotIn("sleep", cmd)
        self.assertIn("分组模式=mode2(互斥卡对)", output)
        self.assertIn("组 1/2: NPU0->NPU1", output)
        self.assertIn("组 2/2: NPU1->NPU0", output)

        # not cross-board -> no TargetContext / SSH usage
        tctx.assert_not_called()

        # summary counts 2 occurrences of "St pass" out of 2*1 expected
        self.assertIn("St pass 应该出现次数为: 2 实际出现次数: 2", output)

    def test_local_rank_limits_cards(self):
        popen, tctx = self._run_local([], rank="4-7", device_num=8)
        output = self.buffer.getvalue()
        self.assertIn("打流卡: 4,5,6,7（共 4 张）", output)
        self.assertIn("预期用例数=12", output)
        self.assertIn("组 1/6: NPU4->NPU5, NPU6->NPU7", output)
        cmd = popen.call_args.args[0]
        self.assertIn("st_svm_p2p_test_009 4 5", cmd)
        self.assertIn("st_svm_p2p_test_009 5 4", cmd)
        self.assertNotIn("st_svm_p2p_test_009 0 ", cmd)
        tctx.assert_not_called()

    def test_local_pair_overrides_rank(self):
        popen, _ = self._run_local(
            [], rank="4-7", pair_spec="0-1", device_num=8)
        output = self.buffer.getvalue()
        self.assertIn("提示: 已指定 -pair，-rank 已忽略", output)
        cmd = popen.call_args.args[0]
        self.assertIn("st_svm_p2p_test_009 0 1", cmd)
        self.assertNotIn("st_svm_p2p_test_009 4 5", cmd)

    def test_local_timeout_wraps_each_case(self):
        proc = mock.MagicMock()
        proc.stdout = []
        proc.wait.return_value = 0
        args = make_svm_args(device_num=2, svm_timeout=30)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc) as popen:
            svm_bandwidth(args)
        self.assertIn("timeout -k 5 30s", popen.call_args.args[0])

    def test_local_single_command_runs_28_cases(self):
        proc = mock.MagicMock()
        proc.stdout = []
        proc.wait.return_value = 0
        args = make_svm_args(device_num=8, svm_mode="mode3", single=True)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc) as popen, \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext") as tctx:
            svm_bandwidth(args)
        cmd = popen.call_args.args[0]
        launches = [line for line in cmd.splitlines()
                    if "st_svm_p2p_test_009" in line
                    and not line.lstrip().startswith("echo")]
        self.assertEqual(len(launches), 28)
        self.assertEqual(cmd.count("wait"), 1)
        output = self.buffer.getvalue()
        self.assertIn("单方向", output)
        self.assertIn("预期用例数=28", output)
        tctx.assert_not_called()

    def test_local_disjoint_mode_command_has_14_rounds(self):
        proc = mock.MagicMock()
        proc.stdout = []
        proc.wait.return_value = 0
        args = make_svm_args(device_num=8, svm_mode="mode2")
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc) as popen, \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext") as tctx:
            svm_bandwidth(args)
        cmd = popen.call_args.args[0]
        launches = [line for line in cmd.splitlines()
                    if "st_svm_p2p_test_009" in line
                    and not line.lstrip().startswith("echo")]
        self.assertEqual(len(launches), 56)
        self.assertEqual(cmd.count("wait"), 14)      # one wait per round
        self.assertNotIn("sleep", cmd)
        output = self.buffer.getvalue()
        self.assertIn("分组模式=mode2(互斥卡对)", output)
        self.assertIn("14 组, 预期用例数=56", output)
        tctx.assert_not_called()

    def test_local_mode3_command_launches_56_at_once(self):
        proc = mock.MagicMock()
        proc.stdout = []
        proc.wait.return_value = 0
        args = make_svm_args(device_num=8, svm_mode="mode3")
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc) as popen, \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext") as tctx:
            svm_bandwidth(args)
        cmd = popen.call_args.args[0]
        launches = [line for line in cmd.splitlines()
                    if "st_svm_p2p_test_009" in line
                    and not line.lstrip().startswith("echo")]
        self.assertEqual(len(launches), 56)
        self.assertEqual(cmd.count("wait"), 1)       # single group, single wait
        self.assertNotIn("sleep", cmd)
        output = self.buffer.getvalue()
        self.assertIn("分组模式=mode3(全部并发)", output)
        self.assertIn("组 1/1: 全部 56 个卡对 (56 个并发)", output)
        tctx.assert_not_called()

    def test_local_mode_pair_spec_limits_cases(self):
        proc = mock.MagicMock()
        proc.stdout = ["St pass\n", "St pass\n", "test_success.\n", "test_success.\n"]
        proc.wait.return_value = 0
        args = make_svm_args(pair_spec="0-1,1-0", device_num=3)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc) as popen:
            svm_bandwidth(args)
        cmd = popen.call_args.args[0]
        self.assertIn("st_svm_p2p_test_009 0 1", cmd)
        self.assertIn("st_svm_p2p_test_009 1 0", cmd)
        self.assertNotIn("for i in", cmd)
        self.assertIn("St pass 应该出现次数为: 2 实际出现次数: 2", self.buffer.getvalue())

    def test_pair_spec_out_of_range_aborts(self):
        args = make_svm_args(pair_spec="0-9", device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen") as popen:
            svm_bandwidth(args)
        self.assertIn("卡号必须在 0-1 范围内", self.buffer.getvalue())
        popen.assert_not_called()

    def test_pair_spec_same_device_aborts(self):
        args = make_svm_args(pair_spec="1-1", device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen") as popen:
            svm_bandwidth(args)
        self.assertIn("源和目的不能是同一张卡", self.buffer.getvalue())
        popen.assert_not_called()

    def test_local_mode_test_fail_marks_failure(self):
        proc = mock.MagicMock()
        proc.stdout = [
            "[hlt_svm_develop_st 711][123] St arg.(cp_mode=9, devid=0, "
            "case_loop_cnt=0, fun_arg=0, 1, 2, 2097152, 1, 0, 0, 0, 0, 0)\n",
            "St pass\n",
            "[file: x][func: main][line: 9416][PID: 123][TID: 123]"
            "test_fail, error:Success\n",
        ]
        proc.wait.return_value = 0
        args = make_svm_args(pair_spec="0-1", device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc):
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("用例 1/1: NPU0->NPU1 [test_fail]", output)
        self.assertIn("test_success 次数: 0, test_fail 次数: 1", output)
        self.assertIn("FAIL", output)

    def test_local_failure_does_not_dump_error_lines(self):
        proc = mock.MagicMock()
        proc.stdout = [
            "[file: x][PID: 123] drvHdcSessionConnect fail, ret: -1\n",
            "[file: y][PID: 123] Open cp failed. (devid=0)\n",
            "[file: x][func: main][line: 9416][PID: 123][TID: 123]"
            "test_fail, error:Success\n",
        ]
        proc.wait.return_value = 0
        args = make_svm_args(pair_spec="0-1", device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc):
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertNotIn("异常输出", output)
        self.assertNotIn("drvHdcSessionConnect fail", output)
        self.assertNotIn("Open cp failed", output)

    def test_local_reports_pairs_without_results(self):
        proc = mock.MagicMock()
        proc.stdout = [
            "[hlt_svm_develop_st 711][123] St arg.(cp_mode=9, devid=0, "
            "case_loop_cnt=0, fun_arg=0, 1, 2, 2097152, 1, 0, 0, 0, 0, 0)\n",
            "[file: x][func: main][line: 9416][PID: 123][TID: 123]test_success.\n",
        ]
        proc.wait.return_value = 0
        args = make_svm_args(pair_spec="0-1,1-0", device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc):
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("用例 2/2: NPU1->NPU0 [无结果，判失败]", output)
        self.assertIn("未产生结果: 1, 失败合计: 1", output)
        self.assertNotIn("NPU1-NPU0.log", output)

    def test_local_writes_pair_log_without_printing_path(self):
        proc = mock.MagicMock()
        proc.stdout = [
            "[hlt_svm_develop_st 711][123] St arg.(cp_mode=9, devid=0, "
            "case_loop_cnt=0, fun_arg=0, 1, 2, 2097152, 1, 0, 0, 0, 0, 0)\n",
            "[file: x][func: main][line: 9416][PID: 123][TID: 123]"
            "test_fail, error:Success\n",
        ]
        proc.wait.return_value = 0
        args = make_svm_args(pair_spec="0-1", device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc) as popen:
            svm_bandwidth(args)
        cmd = popen.call_args.args[0]
        self.assertIn("NPU0-NPU1.log", cmd)
        self.assertIn("| tee ", cmd)
        output = self.buffer.getvalue()
        self.assertNotIn("日志:", output)
        self.assertNotIn("NPU0-NPU1.log", output)

    def test_local_mode_test_success_marks_pass(self):
        proc = mock.MagicMock()
        proc.stdout = [
            "[hlt_svm_develop_st 711][456] St arg.(cp_mode=9, devid=0, "
            "case_loop_cnt=0, fun_arg=0, 1, 2, 2097152, 1, 0, 0, 0, 0, 0)\n",
            "St pass\n",
            "[file: x][func: main][line: 9416][PID: 456][TID: 456]test_success.\n",
        ]
        proc.wait.return_value = 0
        args = make_svm_args(pair_spec="0-1", device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch("subprocess.Popen", return_value=proc):
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("===== 前置检查 =====", output)
        self.assertIn("===== 用例执行 =====", output)
        self.assertIn("===== 结果汇总 =====", output)
        self.assertIn("用例 1/1: NPU0->NPU1 [test_success]", output)
        self.assertIn("test_success 次数: 1, test_fail 次数: 0", output)
        self.assertIn("PASS", output)


class SvmRemoteMeshTest(SvmBandwidthStdoutTest):
    """Remote targets: OS mesh grouping; one target auto-uses local as source."""

    def setUp(self):
        super().setUp()
        for target, value in ((f"{OS_MESH_MODULE}._ensure_os_nopass", True),
                              (f"{OS_MESH_MODULE}._check_server_indexes", True)):
            patcher = mock.patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _target(self, host="10.0.0.2"):
        return types.SimpleNamespace(host=host, user="root", password="pwd")

    def _run(self, tctx, os_conn, process, args=None, local="10.0.0.1"):
        os_conn.command_timeout = 30
        args = args or make_svm_args(ip="10.0.0.2", pwd="pwd",
                                     svm_path="/s/svm", cann_path="/s/cann",
                                     device_num=2)
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", local), \
             mock.patch(f"{MULTI_MODULE}.local_ip_for", return_value=local), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch("subprocess.Popen", return_value=process) as popen:
            svm_bandwidth(args)
        return args, popen

    @staticmethod
    def _client_command(os_conn):
        for call in os_conn.run_command.call_args_list:
            command = call.args[2] if len(call.args) > 2 else ""
            if "st_svm_p2p_cs_test_client" in command:
                return command
        return ""

    def test_remote_missing_file_aborts(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        os_conn = mock.MagicMock()
        os_conn.run_command.return_value = {"stdout": "NOT_EXISTS\n"}
        args, popen = self._run(tctx, os_conn, mock.MagicMock())

        output = self.buffer.getvalue()
        tctx.get_targets.assert_called_once_with("cpu_os")
        os_conn.connect_client.assert_called_once_with(target)
        self.assertIn("svm_path 文件不存在", output)
        self.assertIn("10.0.0.2", output)
        self.assertIn("远程文件检查未通过，终止执行", output)
        popen.assert_not_called()      # source side never started

    def test_remote_not_executable_aborts(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        os_conn = mock.MagicMock()
        os_conn.run_command.return_value = {"stdout": "EXISTS\nNOT_EXECUTABLE\n"}
        args, popen = self._run(tctx, os_conn, mock.MagicMock())

        output = self.buffer.getvalue()
        self.assertIn("svm_path 不可执行且 chmod +x 失败", output)
        self.assertIn("远程文件检查未通过，终止执行", output)
        popen.assert_not_called()

    def test_server_exits_before_ready_aborts(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
        ]
        process = mock.MagicMock()
        process.stdout = ["init\n"]          # no readiness marker, then EOF
        process.wait.return_value = 1
        args, popen = self._run(tctx, os_conn, process)

        output = self.buffer.getvalue()
        self.assertIn("本机 10.0.0.1 作为源 OS 加入", output)
        self.assertIn("10.0.0.1 上的 server 在客户端启动前退出", output)
        popen.assert_called_once()
        self.assertEqual(os_conn.run_command.call_count, 2)   # only file checks

    def test_server_startup_failures_still_run_clients(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups(2, None)
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = (server_ready_lines(2, failed={0})
                          + ["test_success.\n"])
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", device_num=2,
                             port="6000", cycles="5")
        self._run(tctx, os_conn, process, args=args)

        output = self.buffer.getvalue()
        self.assertIn("===== 前置检查 =====", output)
        self.assertIn("===== 用例执行 =====", output)
        self.assertIn("===== 结果汇总 =====", output)
        self.assertIn("启动 10.0.0.1 上的 server（本地）", output)
        self.assertIn("结束 10.0.0.1 上的 server", output)
        self.assertIn("1 个设备启动失败", output)
        self.assertIn("[P1] 用例 1/4: 10.0.0.2:NPU0->10.0.0.1:NPU0 [test_success]",
                      output)
        self.assertIn("[P1] 用例 2/4: 10.0.0.2:NPU1->10.0.0.1:NPU1 [test_success]",
                      output)
        self.assertIn("OS mesh 结果: test_success 4/4", output)
        self.assertIn("st_svm_p2p_cs_test_client",
                      self._client_command(os_conn))

    def test_rank_limits_multi_cards(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups([4, 5, 6, 7], None)
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(8) + ["test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", device_num=8, rank="4-7")
        self._run(tctx, os_conn, process, args=args)

        output = self.buffer.getvalue()
        self.assertIn("打流卡: 4,5,6,7（共 4 张）", output)
        self.assertIn("每对 16 个卡对, 共 16 个用例", output)
        self.assertIn("[P1] 用例 1/16: 10.0.0.2:NPU4->10.0.0.1:NPU4 [test_success]",
                      output)
        self.assertIn("OS mesh 结果: test_success 16/16", output)

    def test_server_command_embeds_arguments(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups(2, None)
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(2) + ["test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", device_num=2,
                             port="6000", cycles="5", ipc_size="2048")
        args, popen = self._run(tctx, os_conn, process, args=args)

        src_cmd = popen.call_args.args[0]
        self.assertIn("st_svm_p2p_cs_test_server", src_cmd)
        self.assertIn("9999 9 0 5", src_cmd)

    def test_pair_spec_uses_selected_pairs(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups(3, [(0, 1), (1, 0)])
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(3) + ["test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", pair_spec="0-1,1-0",
                             device_num=3)
        self._run(tctx, os_conn, process, args=args)

        dst_cmd = self._client_command(os_conn)
        self.assertIn("st_svm_p2p_cs_test_client", dst_cmd)
        self.assertIn(" 3 1 1 ", dst_cmd)   # pair 0-1
        self.assertIn(" 3 0 1 ", dst_cmd)   # pair 1-0
        self.assertNotIn("for i in", dst_cmd)

    def test_full_mesh_includes_same_index(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups(2, None)
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(2) + ["test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", device_num=2)
        self._run(tctx, os_conn, process, args=args)

        dst_cmd = self._client_command(os_conn)
        # 2x2 = 4 个用例，分 2 组，每组 2 个互斥卡对
        self.assertEqual(dst_cmd.count("st_svm_p2p_cs_test_client"), 4)
        self.assertEqual(dst_cmd.count("\nwait\n"), 2)
        self.assertIn(" 3 0 1 st_svm_p2p_cs_test_client 52000 0 ", dst_cmd)  # 0-0
        self.assertIn(" 3 1 1 st_svm_p2p_cs_test_client 52000 1 ", dst_cmd)  # 1-1
        self.assertIn(" 3 1 1 st_svm_p2p_cs_test_client 52000 0 ", dst_cmd)  # 0-1
        self.assertIn(" 3 0 1 st_svm_p2p_cs_test_client 52000 1 ", dst_cmd)  # 1-0

    def test_pair_spec_allows_same_index(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups(2, [(0, 0)])
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(2) + ["test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", pair_spec="0-0",
                             device_num=2)
        self._run(tctx, os_conn, process, args=args)

        self.assertNotIn("不能是同一张卡", self.buffer.getvalue())
        dst_cmd = self._client_command(os_conn)
        self.assertIn("st_svm_p2p_cs_test_client", dst_cmd)
        self.assertIn(" 3 0 1 ", dst_cmd)

    def test_test_fail_lists_pair(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": (
                "@@@SVM_LOG 10.0.0.1-npu2-10.0.0.2-npu3.log\n"
                "[hlt_svm_develop_st 711][789] St arg.(cp_mode=3, devid=3, "
                "case_loop_cnt=0, fun_arg=88888, 2, 2, 2097152, 1, 0, 0, 0, 0, 0)\n"
                "[hlt_svm_develop_st 732][789] St pass.(idx=54, name=st_svm_p2p_test_009, "
                "devid=0, result=2917)\n"
                "[file: x][func: main][line: 9416][PID: 789][TID: 789]"
                "test_fail, error:Success\n"
                "@@@SVM_END\n"
            ), "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(4) + ["server St pass\n", "test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", device_num=4)
        self._run(tctx, os_conn, process, args=args)

        output = self.buffer.getvalue()
        self.assertIn("[P1] 用例 7/16: 10.0.0.2:NPU3->10.0.0.1:NPU2 [test_fail]",
                      output)
        self.assertIn("[P1] client 10.0.0.2->server 10.0.0.1: test_success 0/16",
                      output)
        self.assertIn("OS mesh 结果: test_success 0/16, 失败 1, 无结果 15", output)
        self.assertNotIn("日志:", output)
        self.assertNotIn("10.0.0.1-npu2-10.0.0.2-npu3.log", output)

        log_root = os.path.join(args.log_root, args.check_id)
        run_dir = os.path.join(log_root, os.listdir(log_root)[0])
        pair_log = os.path.join(run_dir, "os-10.0.0.1-to-10.0.0.2",
                                "10.0.0.1-npu2-10.0.0.2-npu3.log")
        self.assertTrue(os.path.isfile(pair_log))
        with open(pair_log, encoding="utf-8") as fp:
            content = fp.read()
        self.assertIn("st_svm_p2p_cs_test_client", content)
        self.assertIn("test_fail", content)

    def test_show_output_prints_destination_output(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups(2, None)
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(2) + ["test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", device_num=2, show_output=True)
        self._run(tctx, os_conn, process, args=args)

        output = self.buffer.getvalue()
        self.assertIn("@@@SVM_LOG 10.0.0.1-npu0-10.0.0.2-npu1.log", output)
        self.assertIn("test_success.", output)

    def test_timeout_prefix_in_client_command(self):
        target = self._target()
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [target]
        groups = build_card_groups(2, None)
        os_conn = mock.MagicMock()
        os_conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        process = mock.MagicMock()
        process.stdout = server_ready_lines(2) + ["test_success.\n"]
        process.wait.return_value = 0
        args = make_svm_args(ip="10.0.0.2", pwd="pwd", svm_path="/s/svm",
                             cann_path="/s/cann", device_num=2, svm_timeout=30)
        self._run(tctx, os_conn, process, args=args)

        self.assertIn("timeout -k 5 30s", self._client_command(os_conn))

    def test_target_resolution_failure_is_reported(self):
        tctx = mock.MagicMock()
        tctx.get_targets.side_effect = ValueError("no cpu os")
        self._run(tctx, mock.MagicMock(), mock.MagicMock())
        output = self.buffer.getvalue()
        self.assertIn("解析目标 OS 失败", output)
        self.assertIn("no cpu os", output)

    def test_keyboard_interrupt_stops_cleanup(self):
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target("10.0.0.1"),
                                         self._target("10.0.0.2")]
        os_conn = mock.MagicMock()
        os_conn.command_timeout = 30
        cleanup = mock.MagicMock()

        class FakeThread:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                pass

            def join(self):
                raise KeyboardInterrupt

        args = make_svm_args(ip="10.0.0.1,10.0.0.2", pwd="pwd",
                             device_num=2, svm_path="/s/svm", cann_path="/s/cann")
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "10.0.0.9"), \
             mock.patch(f"{OS_MESH_MODULE}._ensure_os_nopass", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}._check_remote_target", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch(f"{OS_MESH_MODULE}.CleanupRegistry", return_value=cleanup), \
             mock.patch(f"{OS_MESH_MODULE}.threading.Thread", FakeThread):
            with self.assertRaises(KeyboardInterrupt):
                svm_bandwidth(args)

        cleanup.stop_all.assert_called()
        self.assertIn("收到中断", self.buffer.getvalue())


class SvmMeshNoPassTest(SvmBandwidthStdoutTest):
    """OS passwordless SSH check/configuration before multi-machine execution."""

    def _target(self):
        return types.SimpleNamespace(host="10.0.0.1", user="root", password="pwd")

    def _args(self):
        return make_svm_args(ip="10.0.0.1", pwd="pwd", device_num=2,
                             svm_path="/s/svm", cann_path="/s/cann")

    def _os_conn(self):
        groups = build_card_groups(2, None)
        conn = mock.MagicMock()
        conn.command_timeout = 30
        conn.run_command.side_effect = [
            {"stdout": "EXISTS\nEXECUTABLE\n"},
            {"stdout": "EXISTS\n"},
            {"ok": True, "stdout": mesh_dest_stdout(groups),
             "stderr": "", "returncode": 0},
        ]
        return conn

    def _process(self):
        process = mock.MagicMock()
        process.stdout = server_ready_lines(2) + ["test_success.\n"]
        process.wait.return_value = 0
        return process

    def test_already_configured_skips_copy(self):
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target()]
        os_conn = self._os_conn()
        args = self._args()
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "10.0.0.2"), \
             mock.patch(f"{MULTI_MODULE}.local_ip_for", return_value="10.0.0.2"), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch(f"{OS_MESH_MODULE}._check_server_indexes", return_value=True), \
             mock.patch("subprocess.Popen", return_value=self._process()), \
             mock.patch("sprinkler.auto.base.cluster_nopass._check_paramiko_installed",
                        return_value=True), \
             mock.patch("sprinkler.auto.base.cluster_nopass._prepare_local_key",
                        return_value="ssh-rsa AAAA"), \
             mock.patch("sprinkler.auto.base.cluster_nopass._open_ssh",
                        return_value=mock.MagicMock()) as open_ssh, \
             mock.patch("sprinkler.auto.base.cluster_nopass._append_keys") as append_keys:
            svm_bandwidth(args)
        self.assertIn("OS 免密 OK: 10.0.0.1 (root)", self.buffer.getvalue())
        open_ssh.assert_called_once()
        append_keys.assert_not_called()

    def test_configures_nopass_when_missing(self):
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target()]
        os_conn = self._os_conn()
        args = self._args()
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "10.0.0.2"), \
             mock.patch(f"{MULTI_MODULE}.local_ip_for", return_value="10.0.0.2"), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch(f"{OS_MESH_MODULE}._check_server_indexes", return_value=True), \
             mock.patch("subprocess.Popen", return_value=self._process()), \
             mock.patch("sprinkler.auto.base.cluster_nopass._check_paramiko_installed",
                        return_value=True), \
             mock.patch("sprinkler.auto.base.cluster_nopass._prepare_local_key",
                        return_value="ssh-rsa AAAA"), \
             mock.patch("sprinkler.auto.base.cluster_nopass._open_ssh",
                        side_effect=[Exception("no key"), mock.MagicMock()]), \
             mock.patch("sprinkler.auto.base.cluster_nopass._open_ssh_key_or_password",
                        return_value=(mock.MagicMock(), True)), \
             mock.patch("sprinkler.auto.base.cluster_nopass._append_keys",
                        return_value=(True, "", "")) as append_keys:
            svm_bandwidth(args)
        self.assertIn("OS 免密配置成功: 10.0.0.1 (root)", self.buffer.getvalue())
        append_keys.assert_called_once()

    def test_aborts_when_nopass_config_fails(self):
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target()]
        os_conn = mock.MagicMock()
        args = self._args()
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "10.0.0.2"), \
             mock.patch(f"{MULTI_MODULE}.local_ip_for", return_value="10.0.0.2"), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch("subprocess.Popen") as popen, \
             mock.patch("sprinkler.auto.base.cluster_nopass._check_paramiko_installed",
                        return_value=True), \
             mock.patch("sprinkler.auto.base.cluster_nopass._prepare_local_key",
                        return_value="ssh-rsa AAAA"), \
             mock.patch("sprinkler.auto.base.cluster_nopass._open_ssh",
                        side_effect=Exception("no key")), \
             mock.patch("sprinkler.auto.base.cluster_nopass._open_ssh_key_or_password",
                        return_value=(mock.MagicMock(), True)), \
             mock.patch("sprinkler.auto.base.cluster_nopass._append_keys",
                        return_value=(False, "", "密码错误")):
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("免密配置失败: 密码错误", output)
        self.assertIn("OS 免密检查未通过，终止执行", output)
        os_conn.run_command.assert_not_called()
        popen.assert_not_called()


def mesh_dest_stdout(card_groups, port=88888,
                     source_ip="10.0.0.1", target_ip="10.0.0.2"):
    """Destination output with one marked log per card pair.

    Mirrors the real st_svm_p2p_cs_test_client output: the process devid is the
    destination card and fun_arg carries (base port, source card).
    """
    lines = []
    pid = 5000
    for group in card_groups:
        for source, destination in group:
            pid += 1
            name = pair_log_name(source_ip, source, target_ip, destination)
            lines.append(f"{PAIR_LOG_MARKER}{name}")
            lines.append(
                f"[hlt_svm_develop_st 711][{pid}] St arg.(cp_mode=3, devid={destination}, "
                f"case_loop_cnt=0, fun_arg={port}, {source}, 2, 2097152, 1, 0, 0, 0, 0, 0)")
            lines.append(
                f"[file: x][func: main][line: 9416][PID: {pid}][TID: {pid}]test_success.")
            lines.append(PAIR_LOG_END)
    return "\n".join(lines) + "\n"


class SvmOsMeshTest(SvmBandwidthStdoutTest):
    """Cabinet OS mesh scheduling and execution."""

    def _target(self, host):
        return types.SimpleNamespace(host=host, user="root", password="pwd")

    def _args(self):
        return make_svm_args(ip="10.0.0.1,10.0.0.2", pwd="pwd",
                             device_num=2,
                             svm_path="/s/svm", cann_path="/s/cann")

    def test_local_source_pair_passes(self):
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target("10.0.0.2")]
        card_groups = build_card_groups(2, None)
        src_proc = mock.MagicMock()
        src_proc.stdout = server_ready_lines(2) + ["test_success.\n"]
        src_proc.wait.return_value = 0
        os_conn = mock.MagicMock()
        os_conn.command_timeout = 30
        os_conn.run_command.return_value = {
            "ok": True, "stdout": mesh_dest_stdout(card_groups),
            "stderr": "", "returncode": 0}
        args = self._args()
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "10.0.0.1"), \
             mock.patch(f"{MULTI_MODULE}.local_ip_for", return_value="10.0.0.1"), \
             mock.patch(f"{OS_MESH_MODULE}._ensure_os_nopass", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}._check_server_indexes", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}._check_remote_target", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch("subprocess.Popen", return_value=src_proc) as popen:
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("OS mesh 结果: test_success 4/4", output)
        self.assertIn("PASS", output)
        popen.assert_called_once()
        log_root = os.path.join(args.log_root, args.check_id)
        run_dir = os.path.join(log_root, os.listdir(log_root)[0])
        pair_dir = os.path.join(run_dir, "os-10.0.0.1-to-10.0.0.2")
        self.assertTrue(os.path.isdir(pair_dir))
        self.assertTrue(os.path.isfile(os.path.join(pair_dir, "server.log")))
        for group in card_groups:
            for source, destination in group:
                self.assertTrue(os.path.isfile(os.path.join(
                    pair_dir,
                    f"10.0.0.1-npu{source}-10.0.0.2-npu{destination}.log")))
        with open(os.path.join(run_dir, "svm_summary.json"), encoding="utf-8") as fp:
            summary = json.load(fp)
        self.assertEqual(summary["total"]["failed"], 0)
        self.assertEqual(summary["total"]["test_fail"], 0)
        self.assertEqual(summary["total"]["missing"], 0)

    def test_single_target_uses_local_as_source(self):
        """-ip 只给一个 OS 时，本机自动作为源 OS（server），对端跑 client。"""
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target("10.0.0.2")]
        card_groups = build_card_groups(2, None)
        src_proc = mock.MagicMock()
        src_proc.stdout = server_ready_lines(2) + ["test_success.\n"]
        src_proc.wait.return_value = 0
        os_conn = mock.MagicMock()
        os_conn.command_timeout = 30
        os_conn.run_command.return_value = {
            "ok": True, "stdout": mesh_dest_stdout(card_groups),
            "stderr": "", "returncode": 0}
        args = make_svm_args(ip="10.0.0.2", pwd="pwd",
                             device_num=2, svm_path="/s/svm", cann_path="/s/cann")
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "10.0.0.1"), \
             mock.patch(f"{MULTI_MODULE}.local_ip_for", return_value="10.0.0.1"), \
             mock.patch(f"{OS_MESH_MODULE}._ensure_os_nopass", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}._check_server_indexes", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}._check_remote_target", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch("subprocess.Popen", return_value=src_proc) as popen:
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("本机 10.0.0.1 作为源 OS 加入", output)
        self.assertIn("OS mesh 结果: test_success 4/4", output)
        popen.assert_called_once()
        client_commands = [call.args[2] for call in os_conn.run_command.call_args_list
                           if "st_svm_p2p_cs_test_client" in call.args[2]]
        self.assertTrue(client_commands)
        self.assertIn("<<< 10.0.0.1", client_commands[0])
        log_root = os.path.join(args.log_root, args.check_id)
        run_dir = os.path.join(log_root, os.listdir(log_root)[0])
        self.assertTrue(os.path.isdir(
            os.path.join(run_dir, "os-10.0.0.1-to-10.0.0.2")))

    def test_remote_source_pair_passes(self):
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target("10.0.0.1"),
                                         self._target("10.0.0.2")]
        card_groups = build_card_groups(2, None)
        ready_text = "".join(server_ready_lines(2))
        server_text = ready_text + "test_success.\n"
        process = mock.MagicMock()
        process.stdout = server_ready_lines(2) + ["test_success.\n"]
        process.wait.return_value = 0

        class FakeSSH:
            command_timeout = 30

            def __init__(self):
                self.commands = []

            def connect_client(self, target):
                return None

            def run_command(self, client, target, command, on_stdout=None):
                self.commands.append(command)
                if "tail -n 200" in command:
                    return {"ok": True,
                            "stdout": ready_text + "@@@SVM_SERVER_STATE\nALIVE\n"}
                if "st_svm_p2p_cs_test_client" in command:
                    source_ip = next(
                        (ip for ip in ("9.9.9.9", "10.0.0.1")
                         if f"<<< {ip}" in command), target.host)
                    dest_stdout = mesh_dest_stdout(
                        card_groups, source_ip=source_ip, target_ip=target.host)
                    if on_stdout is not None:
                        on_stdout(dest_stdout)
                    return {"ok": True, "stdout": dest_stdout}
                if "cat " in command and "server.log" in command:
                    return {"ok": True, "stdout": server_text}
                return {"ok": True, "stdout": ""}

        fake = FakeSSH()
        args = self._args()
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "9.9.9.9"), \
             mock.patch(f"{MULTI_MODULE}.local_ip_for", return_value="9.9.9.9"), \
             mock.patch(f"{OS_MESH_MODULE}._ensure_os_nopass", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}._check_server_indexes", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}._check_remote_target", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=fake), \
             mock.patch("subprocess.Popen", return_value=process) as popen:
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("本机 9.9.9.9 作为源 OS 加入", output)
        self.assertIn("OS mesh: 3 个 OS, 3 对", output)
        self.assertIn("启动 10.0.0.1 上的 server（远端）", output)
        self.assertIn("结束 10.0.0.1 上的 server", output)
        self.assertIn("OS mesh 结果: test_success 12/12", output)
        self.assertEqual(popen.call_count, 2)   # 本机作为源的两个 OS 对
        joined = "\n".join(fake.commands)
        self.assertIn("setsid", joined)
        self.assertIn("st_svm_p2p_cs_test_client", joined)
        self.assertIn("kill -TERM", joined)

    def test_three_remote_targets_include_local_as_fourth_os(self):
        targets = [self._target("10.0.0.1"),
                   self._target("10.0.0.2"),
                   self._target("10.0.0.3")]
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = targets
        calls = []

        def fake_execute(args, run_log, verbose, source, target, groups,
                         expected_cards, pair_dir, cleanup, pair_tag=""):
            calls.append((pair_tag, source.host, target.host))
            return {"source": source.host, "target": target.host,
                    "success": expected_cards, "fail": 0, "missing": 0,
                    "pass": True, "elapsed": 0.0, "outcome": "ok"}

        checked_targets = []
        nopass_targets = []

        def fake_nopass(items, run_log):
            nopass_targets.extend(item.host for item in items)
            return True

        def fake_index(items, run_log):
            checked_targets.extend(item.host for item in items)
            return True

        os_conn = mock.MagicMock()
        os_conn.connect_client.return_value = mock.MagicMock()
        args = make_svm_args(ip="10.0.0.1,10.0.0.2,10.0.0.3", pwd="pwd",
                             device_num=2, svm_path="/s/svm", cann_path="/s/cann")
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{MULTI_MODULE}.local_ip", "9.9.9.9"), \
             mock.patch(f"{OS_MESH_MODULE}._ensure_os_nopass", side_effect=fake_nopass), \
             mock.patch(f"{OS_MESH_MODULE}._check_server_indexes", side_effect=fake_index), \
             mock.patch(f"{OS_MESH_MODULE}._check_remote_target", return_value=True), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector", return_value=os_conn), \
             mock.patch(f"{OS_MESH_MODULE}._execute_os_pair",
                        side_effect=fake_execute), \
             mock.patch(f"{OS_MESH_MODULE}.write_os_mesh_report") as write_report:
            svm_bandwidth(args)

        output = self.buffer.getvalue()
        self.assertIn("本机 9.9.9.9 作为源 OS 加入", output)
        self.assertIn("OS mesh: 4 个 OS, 6 对", output)
        self.assertIn("共 24 个用例", output)
        self.assertIn("OS 组 1/3", output)
        self.assertIn("OS mesh 结果: test_success 24/24", output)
        self.assertIn("OS mesh 结果矩阵:", output)
        write_report.assert_called_once()
        report_path, os_hosts, results, expected_cards = write_report.call_args.args
        self.assertEqual(report_path.name, REPORT_FILENAME)
        self.assertEqual(os_hosts,
                         ["9.9.9.9", "10.0.0.1", "10.0.0.2", "10.0.0.3"])
        self.assertEqual(len(results), 6)
        self.assertEqual(expected_cards, 4)
        self.assertEqual(nopass_targets,
                         ["9.9.9.9", "10.0.0.1", "10.0.0.2", "10.0.0.3"])
        self.assertEqual(checked_targets, nopass_targets)
        self.assertEqual(dict((tag, (src, dst)) for tag, src, dst in calls), {
            "P1": ("9.9.9.9", "10.0.0.1"),
            "P2": ("10.0.0.2", "10.0.0.3"),
            "P3": ("9.9.9.9", "10.0.0.2"),
            "P4": ("10.0.0.1", "10.0.0.3"),
            "P5": ("9.9.9.9", "10.0.0.3"),
            "P6": ("10.0.0.1", "10.0.0.2"),
        })

    def test_server_index_duplicate_aborts(self):
        tctx = mock.MagicMock()
        tctx.get_targets.return_value = [self._target("10.0.0.1"),
                                         self._target("10.0.0.2")]
        index_conn = mock.MagicMock()
        index_conn.run_command.return_value = {
            "ok": True,
            "stdout": "        Server Index                   : 0\n",
        }
        args = self._args()
        with self.patch_isfile({args.svm_path, args.cann_path}), \
             mock.patch(f"{OS_MESH_MODULE}.TargetContext", return_value=tctx), \
             mock.patch(f"{OS_MESH_MODULE}._ensure_os_nopass", return_value=True), \
             mock.patch(f"{MULTI_MODULE}.is_local_host", return_value=False), \
             mock.patch(f"{MULTI_MODULE}.SSHOSConnector", return_value=index_conn), \
             mock.patch(f"{OS_MESH_MODULE}.SSHOSConnector") as os_conn, \
             mock.patch("subprocess.Popen") as popen:
            svm_bandwidth(args)
        output = self.buffer.getvalue()
        self.assertIn("OS 10.0.0.1 的 Server Index: 0", output)
        self.assertIn("OS 10.0.0.2 的 Server Index: 0", output)
        self.assertIn("Server Index 相同（0）", output)
        self.assertIn("Server Index 检查未通过，终止执行", output)
        os_conn.assert_not_called()
        popen.assert_not_called()




class SvmOsMeshReportTest(unittest.TestCase):
    """OS mesh Excel matrix data: only executed directions have cells."""

    def test_matrix_only_fills_executed_direction(self):
        hosts, cells = build_os_mesh_matrix(
            ["L", "R1", "R2", "R3"],
            [{"source": "L", "target": "R1", "success": 4, "pass": True},
             {"source": "R2", "target": "R3", "success": 3, "pass": False}],
            expected_cards=4)
        self.assertEqual(hosts, ["L", "R1", "R2", "R3"])
        self.assertEqual(cells[("L", "R1")], {"text": "4/4", "pass": True})
        self.assertEqual(cells[("R2", "R3")], {"text": "3/4", "pass": False})
        self.assertNotIn(("R1", "L"), cells)
        self.assertNotIn(("L", "L"), cells)

    def test_matrix_ignores_unknown_hosts_and_duplicates(self):
        hosts, cells = build_os_mesh_matrix(
            ["L", "R1", "L"],
            [{"source": "L", "target": "R2", "success": 4, "pass": True},
             {"source": "L", "target": "R1", "success": 0, "pass": False}],
            expected_cards=4)
        self.assertEqual(hosts, ["L", "R1"])
        self.assertEqual(cells, {("L", "R1"): {"text": "0/4", "pass": False}})

    def test_write_xlsx_matrix_colors(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory(prefix="svm-report-") as tmp:
            path = os.path.join(tmp, REPORT_FILENAME)
            write_os_mesh_report(
                path, ["L", "R1", "R2"],
                [{"source": "L", "target": "R1", "success": 4, "pass": True},
                 {"source": "R1", "target": "R2", "success": 3, "pass": False}],
                expected_cards=4)
            self.assertTrue(os.path.isfile(path))
            sheet = load_workbook(path).active
            self.assertEqual(sheet.cell(2, 3).value, "4/4")
            self.assertTrue(sheet.cell(2, 3).fill.fgColor.rgb.endswith("C6EFCE"))
            self.assertEqual(sheet.cell(3, 4).value, "3/4")
            self.assertTrue(sheet.cell(3, 4).fill.fgColor.rgb.endswith("FFC7CE"))
            self.assertIsNone(sheet.cell(3, 2).value)   # reverse direction blank
            self.assertEqual(sheet.cell(2, 1).value, "L")
            self.assertEqual(sheet.cell(1, 3).value, "R1")


class SvmMultiMachineDetectionTest(unittest.TestCase):
    """Multi-machine mode is selected by any target selector argument."""

    def test_structured_node_uses_multi_machine_without_xlsx(self):
        args = make_svm_args(node="{s0:[c1:0-7]}", xlsx=None)
        self.assertTrue(_is_multi_machine(args))

    def test_xlsx_alone_uses_multi_machine(self):
        args = make_svm_args(node="", xlsx="/path/superpod_0.xlsx")
        self.assertTrue(_is_multi_machine(args))

    def test_sp_ca_ip_use_multi_machine(self):
        self.assertTrue(_is_multi_machine(make_svm_args(node="", sp="0")))
        self.assertTrue(_is_multi_machine(make_svm_args(node="", ca="1")))
        self.assertTrue(_is_multi_machine(make_svm_args(node="", ip="10.0.0.2")))

    def test_no_target_selector_runs_local(self):
        self.assertFalse(_is_multi_machine(make_svm_args(node="", xlsx=None)))


class SvmPathResolveTest(SvmBandwidthStdoutTest):
    """-svm-path accepts a binary file or a test directory with lib/host."""

    def setUp(self):
        super().setUp()
        self.root = tempfile.mkdtemp(prefix="svm-path-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def _write(self, relative, mode=0o755):
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fp:
            fp.write("#!/bin/sh\n")
        os.chmod(path, mode)
        return path

    def test_svm_bandwidth_accepts_test_directory(self):
        binary = self._write(os.path.join("lib", "host", SVM_BINARY_NAME))
        cann = self._write("set_env.sh", 0o644)
        proc = mock.MagicMock()
        proc.stdout = []
        proc.wait.return_value = 0
        args = make_svm_args(svm_path=self.root, cann_path=cann, device_num=2)
        with mock.patch("subprocess.Popen", return_value=proc) as popen:
            svm_bandwidth(args)
        cmd = popen.call_args.args[0]
        self.assertIn(binary, cmd)
        self.assertIn(f"svm_path: {self.root} -> {binary}", self.buffer.getvalue())






if __name__ == "__main__":
    unittest.main()
