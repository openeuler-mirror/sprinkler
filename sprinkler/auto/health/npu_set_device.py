"""NPU set_device 检查：逐卡校验 torch.npu.set_device()。"""

import argparse
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import traceback
from types import SimpleNamespace

from sprinkler.base.ranges import parse_range
from sprinkler.logging import log as _console_log
from sprinkler.utils.utils import package_path

CHECK_ID = "npu_set_device"
DEFAULT_CANN_PATH = "/usr/local/Ascend/cann/set_env.sh"
MODULE_NAME = "sprinkler.auto.health.npu_set_device"
DEFAULT_RANK_SPEC = "0-7"
DEFAULT_DEVICE_TIMEOUT = 60
RESULT_LOG_ENV = "SPRINKLER_NPU_SET_DEVICE_LOG"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_FILE_ONLY_MARK = "@@@SPRINKLER_FILE_ONLY@@@"
_LOG_LOCK = threading.Lock()


def _log_line(level, message):
    return (f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {level:5} | {CHECK_ID} | "
            f"{message}\n")


def _append_log_file(path, text):
    if not path:
        return
    try:
        with _LOG_LOCK, open(path, "a", encoding="utf-8", errors="replace") as fp:
            fp.write(text)
    except OSError:
        pass


def log(level, message):
    _console_log(level, CHECK_ID, message)
    path = os.environ.get(RESULT_LOG_ENV, "")
    if path:
        _append_log_file(path, _log_line(level, message))


def _card_log_path(device_id):
    log_path = os.environ.get(RESULT_LOG_ENV, "")
    if not log_path:
        return ""
    return os.path.join(os.path.dirname(log_path), f"NPU{device_id}.log")


def _log_card_failure(device_id, message):
    log("FAIL", message)
    _append_log_file(_card_log_path(device_id), _log_line("FAIL", message))


def _log_traceback(label, tb_text, emit_marker=False):
    """堆栈只写日志文件；emit_marker 时通过 stdout 标记交给父进程写卡日志。"""
    lines = str(tb_text or "").rstrip().splitlines()
    result_path = os.environ.get(RESULT_LOG_ENV, "")
    if not lines or not result_path:
        return
    entries = [f"{label} 异常堆栈:"] + [f"  {line}" for line in lines]
    for message in entries:
        line = _log_line("ERROR", message)
        _append_log_file(result_path, line)
        if emit_marker:
            sys.stdout.write(_FILE_ONLY_MARK + line)
    if emit_marker:
        sys.stdout.flush()


def _pump_child_output(stream, lines):
    try:
        for line in stream:
            if line.startswith(_FILE_ONLY_MARK):
                lines.append(_ANSI_RE.sub("", line[len(_FILE_ONLY_MARK):]))
                continue
            sys.stdout.write(line)
            sys.stdout.flush()
            lines.append(_ANSI_RE.sub("", line))
    except Exception:
        pass
    finally:
        stream.close()


def _ensure_result_log(args):
    if os.environ.get(RESULT_LOG_ENV):
        return
    try:
        from sprinkler.base.log import RunLog
        run_log = RunLog(args, CHECK_ID)
        if run_log.path is not None:
            os.environ[RESULT_LOG_ENV] = str(run_log.path / "run.log")
    except Exception:
        pass


def _child_script(conda_env, cann_path, python_exe, rank_spec="", timeout=None):
    repo_root = str(package_path().parent)
    lines = ["set -e"]
    if conda_env:
        lines += [
            'if command -v conda >/dev/null 2>&1; then',
            '  eval "$(conda shell.bash hook)" >/dev/null 2>&1 || true',
            'else',
            '  for f in "$HOME/miniconda3/etc/profile.d/conda.sh" "$HOME/anaconda3/etc/profile.d/conda.sh" '
            '"/home/pckg/miniconda3/etc/profile.d/conda.sh" "/opt/conda/etc/profile.d/conda.sh"; do',
            '    if [ -f "$f" ]; then . "$f"; break; fi',
            '  done',
            'fi',
            'command -v conda >/dev/null 2>&1 || '
            '{ echo "ERROR: 未找到 conda，无法激活 -conda-env" >&2; exit 2; }',
            f'conda activate {shlex.quote(conda_env)} || '
            '{ echo "ERROR: conda activate 失败" >&2; exit 2; }',
            'python_exe=python',
        ]
    else:
        lines.append(f'python_exe={shlex.quote(python_exe)}')
    if cann_path:
        # set_env.sh 内非关键命令可能返回非零，不能让 set -e 提前中断
        lines += [
            'set +e',
            f'. {shlex.quote(cann_path)} >/dev/null 2>&1 || true',
            'set -e',
        ]
    lines.append(f'export PYTHONPATH={shlex.quote(repo_root)}"${{PYTHONPATH:+:$PYTHONPATH}}"')
    cmd = f"-m {MODULE_NAME}"
    if rank_spec:
        cmd += f" --rank {shlex.quote(str(rank_spec))}"
    if timeout is not None:
        cmd += f" --timeout {shlex.quote(str(timeout))}"
    lines.append(f'exec "$python_exe" {cmd}')
    return "\n".join(lines)


def _run_in_child(conda_env, cann_path, rank_spec="", timeout=None):
    script = _child_script(conda_env, cann_path, sys.executable, rank_spec, timeout)
    log("INFO", f"在子进程中运行检查（conda_env={conda_env or '-'}, cann_path={cann_path or '-'}）")
    try:
        return subprocess.call(["bash", "-c", script])
    except OSError as exc:
        log("FAIL", f"启动子进程失败: {exc}")
        return 1


def _child_env():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(package_path().parent), env.get("PYTHONPATH", "")]))
    return env


def _resolve_ranks(args):
    spec = str(getattr(args, "rank", "") or "").strip() or DEFAULT_RANK_SPEC
    try:
        ranks = parse_range(spec)
    except ValueError as exc:
        log("FAIL", f"-rank 参数无效: {spec} ({exc})")
        return None, spec
    if not ranks:
        log("FAIL", f"-rank 参数无效: {spec}")
        return None, spec
    return ranks, spec


def _resolve_timeout(args):
    raw = getattr(args, "timeout", DEFAULT_DEVICE_TIMEOUT)
    try:
        timeout = DEFAULT_DEVICE_TIMEOUT if raw is None else int(raw)
    except (TypeError, ValueError):
        timeout = 0
    if timeout <= 0:
        log("FAIL", f"-timeout 参数无效: {raw}")
        return 0
    return timeout


def _test_single_device(torch, device_id, timeout):
    try:
        outcome = {}
        done = threading.Event()

        def device_operation():
            try:
                torch.npu.set_device(device_id)
                outcome["current"] = torch.npu.current_device()
            except Exception as exc:
                outcome["exc"] = exc
                outcome["tb"] = traceback.format_exc()
            finally:
                done.set()

        thread = threading.Thread(target=device_operation, daemon=True)
        thread.start()
        done.wait(timeout=timeout)

        if not done.is_set():
            log("FAIL", f"npu {device_id} 操作超时（超过{timeout}秒）")
            frame = sys._current_frames().get(thread.ident)
            if frame is not None:
                _log_traceback(f"npu {device_id} 超时线程",
                               "".join(traceback.format_stack(frame)), emit_marker=True)
            return False

        if "exc" in outcome:
            log("FAIL", f"npu {device_id} set device失败: {outcome['exc']}")
            _log_traceback(f"npu {device_id}", outcome["tb"], emit_marker=True)
            return False

        current = outcome.get("current")
        if current == device_id:
            log("PASS", f"npu {device_id} set device设置成功")
            return True
        log("FAIL", f"npu {device_id} set device异常: 当前设备为 {current}")
        return False
    except Exception as exc:
        log("FAIL", f"npu {device_id} set device失败: {exc}")
        _log_traceback(f"npu {device_id}", traceback.format_exc(), emit_marker=True)
        return False


def _check_single_device(device_id, timeout):
    try:
        import torch
        import torch_npu  # noqa: F401
    except ImportError as exc:
        log("FAIL", f"依赖未安装: {exc.name}，请执行: pip install {exc.name}")
        _log_traceback(f"npu {device_id}", traceback.format_exc(), emit_marker=True)
        return 1
    except OSError as exc:
        log("FAIL", f"CANN库加载失败({exc})，请先执行: source /usr/local/Ascend/ascend-toolkit/set_env.sh")
        _log_traceback(f"npu {device_id}", traceback.format_exc(), emit_marker=True)
        return 1
    return 0 if _test_single_device(torch, device_id, timeout) else 1


def npu_set_device_check(args):
    top_level = not os.environ.get(RESULT_LOG_ENV)
    if top_level:
        _ensure_result_log(args)
    rc = _run_set_device_check(args)
    if top_level:
        log_path = os.environ.get(RESULT_LOG_ENV, "")
        if log_path:
            log("INFO", f"结果日志: {log_path}")
    return rc


def _run_set_device_check(args):
    conda_env = str(getattr(args, "conda_env", "") or "").strip()
    cann_path = str(getattr(args, "cann_path", "") or "").strip()
    if cann_path:
        cann_path = os.path.expanduser(cann_path)
        if not os.path.isfile(cann_path):
            if cann_path != os.path.expanduser(DEFAULT_CANN_PATH):
                log("FAIL", f"CANN set_env 文件不存在: {cann_path}")
                return 1
            cann_path = ""

    timeout = _resolve_timeout(args)
    if timeout <= 0:
        return 1
    device_ids, rank_spec = _resolve_ranks(args)
    if device_ids is None:
        return 1

    if conda_env or cann_path:
        return _run_in_child(conda_env, cann_path, rank_spec, timeout)

    log("INFO", "开始测试 torch.npu.set_device()")
    failed_devices = []

    def signal_handler(signum, frame):
        log("WARN", f"收到信号 {signum}，正在退出...")
        sys.exit(124)

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    try:
        import torch
        import torch_npu  # noqa: F401
    except ImportError as exc:
        log("FAIL", f"依赖未安装: {exc.name}，请执行: pip install {exc.name}")
        return 1
    except OSError as exc:
        log("FAIL", f"CANN库加载失败({exc})，请先执行: source /usr/local/Ascend/ascend-toolkit/set_env.sh")
        return 1

    if not (os.environ.get("ASCEND_TOOLKIT_HOME") or os.environ.get("ASCEND_HOME_PATH")):
        log("WARN", "未检测到CANN环境变量，可能未执行set_env.sh")

    try:
        if not torch.npu.is_available():
            log("FAIL", "SetDevice 无NPU")
            log("ERROR", "无可用NPU，请检查驱动(npu-smi info)及CANN环境")
            return 1

        device_count = torch.npu.device_count()
        log("INFO", f"NPU可用，设备数量: {device_count}")
        log("INFO", f"rank={rank_spec} devices={','.join(map(str, device_ids))} timeout={timeout}s")

        start_time = time.time()
        child_env = _child_env()
        procs, readers, outputs = {}, {}, {}
        for device_id in device_ids:
            if device_id >= device_count:
                _log_card_failure(device_id, f"npu {device_id} 不存在 (系统只有 {device_count} 个设备)")
                failed_devices.append(device_id)
                continue
            cmd = [sys.executable, "-m", MODULE_NAME, "--device", str(device_id),
                   "--timeout", str(timeout)]
            card_log = _card_log_path(device_id)
            try:
                if card_log:
                    proc = subprocess.Popen(
                        cmd, env=child_env, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, bufsize=1,
                        errors="replace")
                    lines = []
                    outputs[device_id] = lines
                    reader = threading.Thread(target=_pump_child_output,
                                              args=(proc.stdout, lines), daemon=True)
                    reader.start()
                    readers[device_id] = reader
                else:
                    proc = subprocess.Popen(cmd, env=child_env)
                procs[device_id] = proc
            except OSError as exc:
                _log_card_failure(device_id, f"npu {device_id} 启动子进程失败: {exc}")
                failed_devices.append(device_id)

        for device_id, proc in procs.items():
            rc = proc.wait()
            reader = readers.get(device_id)
            if reader is not None:
                reader.join()
            if rc != 0:
                failed_devices.append(device_id)
                card_log = _card_log_path(device_id)
                if card_log:
                    content = "".join(outputs.get(device_id, [])) or _log_line(
                        "FAIL", f"npu {device_id} 子进程异常退出 (rc={rc})")
                    _append_log_file(card_log, content)

        log("INFO", f"设备测试完成，总用时: {time.time() - start_time:.1f}秒")
    except Exception as exc:
        log("FAIL", f"Python代码执行异常: {exc}")
        _log_traceback("Python执行", traceback.format_exc())
        return 1

    if failed_devices:
        total = len(device_ids)
        log("FAIL", f"SetDevice: {total - len(failed_devices)}/{total}")
        return 1
    log("PASS", "SetDevice PASS")
    return 0


def _main():
    parser = argparse.ArgumentParser(prog=MODULE_NAME)
    parser.add_argument("--device", type=int)
    parser.add_argument("--rank")
    parser.add_argument("--timeout", type=int)
    namespace = parser.parse_args()
    if namespace.device is not None:
        timeout = (namespace.timeout if namespace.timeout and namespace.timeout > 0
                   else DEFAULT_DEVICE_TIMEOUT)
        return _check_single_device(namespace.device, timeout)
    return npu_set_device_check(SimpleNamespace(
        check_id=CHECK_ID, rank=namespace.rank, timeout=namespace.timeout))


if __name__ == "__main__":
    sys.exit(_main())
