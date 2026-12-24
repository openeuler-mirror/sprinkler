"""多机 SVM 打流的公共原语。

包含本地地址判定、OS 免密、远程文件检查、server 生命周期、卡对分组
与目的侧日志拆分；OS 级调度在 os_mesh.py。
"""

import os
import re
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

from sprinkler.auto.bandwidth.svm.commands import quote
from sprinkler.auto.bandwidth.svm.output import PairLogParser
from sprinkler.auto.bandwidth.svm.schedule import greedy_disjoint_sides, normalized_cards
from sprinkler.connect.ssh.os import SSHOSConnector

SERVER_READY_TIMEOUT = 30
SERVER_EXIT_TIMEOUT = 10
SERVER_INDEX_TIMEOUT = 30
SPOD_INFO_COMMAND = "npu-smi info -t spod-info -i 0"
_SERVER_READY_RE = re.compile(r"等待客户端连接.*?devid=(\d+)")
_SERVER_FAIL_RE = re.compile(r"(?:Open device app fail|St fail\.).*?devid=(\d+)")
_SERVER_INDEX_RE = re.compile(r"^\s*Server Index\s*:\s*(\d+)\s*$",
                              re.IGNORECASE | re.MULTILINE)

local_ip = socket.gethostbyname(socket.gethostname())


def local_ip_for(host):
    """Outbound local IP used to reach host (UDP connect sends no packets)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((str(host), 9))
            return sock.getsockname()[0]
    except OSError:
        return local_ip


def is_local_host(host):
    host = str(host or "")
    if not host:
        return False
    if host in {local_ip, socket.gethostname(), "127.0.0.1", "::1"}:
        return True
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None)}
    except OSError:
        return False
    return host in addresses


def terminate_process(process):
    """Terminate a local process group (idempotent)."""
    if process.poll() is not None:
        return
    if not hasattr(os, "killpg"):
        process.terminate()
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except OSError:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except OSError:
            process.kill()


class CleanupRegistry:
    """Track in-flight local/remote work so Ctrl-C can stop it."""

    def __init__(self, run_log):
        self.run_log = run_log
        self._lock = threading.RLock()
        self._items = {}
        self.cancelled = False

    def register(self, token, stop):
        with self._lock:
            if not self.cancelled:
                self._items[token] = stop
                return
        stop()

    def unregister(self, token):
        with self._lock:
            self._items.pop(token, None)

    def stop_all(self):
        with self._lock:
            self.cancelled = True
            items = list(self._items.values())
            self._items.clear()
        for stop in items:
            try:
                stop()
            except Exception as exc:
                self.run_log.fail(f"清理失败: {exc}")


def _passwordless_ssh_ok(cred):
    """Try a key-only SSH login; True when the control host can already log in."""
    from sprinkler.auto.base import cluster_nopass as nopass

    try:
        client = nopass._open_ssh(cred)
    except Exception:
        return False
    client.close()
    return True


def _install_local_key(cred, public_key):
    """Append the local public key to the OS authorized_keys. Returns (ok, error)."""
    from sprinkler.auto.base import cluster_nopass as nopass

    client = None
    try:
        client, _ = nopass._open_ssh_key_or_password(cred)
        ok, _, error = nopass._append_keys(client, [public_key], timeout=15)
        if not ok:
            return False, error
    except Exception as exc:
        return False, nopass._format_ssh_error(exc)
    finally:
        if client is not None:
            client.close()
    if not _passwordless_ssh_ok(cred):
        return False, "公钥写入后仍未通过免密验证"
    return True, ""


def _ensure_os_nopass(targets, run_log):
    """Check control-host -> OS passwordless SSH and configure it when missing."""
    from sprinkler.auto.base import cluster_nopass as nopass
    from sprinkler.utils.password_prompt import prompt_password

    if not nopass._check_paramiko_installed(run_log):
        return False
    try:
        public_key = nopass._prepare_local_key(Path.home() / ".ssh", run_log)
    except Exception as exc:
        run_log.fail(f"错误: SSH 密钥准备失败: {exc}")
        return False

    all_ok = True
    for target in targets:
        host = str(getattr(target, "host", "") or "")
        user = str(getattr(target, "user", "") or "root")
        if not host or is_local_host(host):
            continue
        password = str(getattr(target, "password", "") or "")
        cred = nopass.NodeCred(host=host, user=user, password=password,
                               port=int(getattr(target, "port", 22) or 22))
        if _passwordless_ssh_ok(cred):
            run_log.info(f"OS 免密 OK: {host} ({user})")
            continue
        if not password:
            cred.password = prompt_password("os", "OS")
        if not cred.password:
            run_log.fail(f"错误: {host} ({user}) 未配置免密且没有可用密码，无法自动配置")
            all_ok = False
            continue
        ok, error = _install_local_key(cred, public_key)
        if ok:
            run_log.info(f"OS 免密配置成功: {host} ({user})")
        else:
            run_log.fail(f"错误: {host} ({user}) 免密配置失败: {error}")
            all_ok = False
    return all_ok


def _local_spod_info():
    """Run spod-info on the local OS. Returns (stdout, error_text)."""
    try:
        completed = subprocess.run(
            SPOD_INFO_COMMAND.split(), capture_output=True, text=True,
            timeout=SERVER_INDEX_TIMEOUT)
    except FileNotFoundError:
        return None, "npu-smi 命令不存在"
    except subprocess.TimeoutExpired:
        return None, f"npu-smi 执行超时（{SERVER_INDEX_TIMEOUT}s）"
    except OSError as exc:
        return None, f"npu-smi 执行失败: {exc}"
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        reason = f"（{detail.splitlines()[-1].strip()}）" if detail else ""
        return None, f"npu-smi 返回码 {completed.returncode}{reason}"
    return completed.stdout or "", ""


def _query_server_index(conn, target):
    """Return (server_index, error_text) queried from one OS."""
    if is_local_host(target.host):
        output, error = _local_spod_info()
        if output is None:
            return None, error
    else:
        try:
            result = conn.run_command(None, target, SPOD_INFO_COMMAND)
        except Exception as exc:
            return None, f"命令执行异常: {exc}"
        if result.get("ok") is False:
            detail = (result.get("stderr") or result.get("error_type")
                      or f"rc={result.get('returncode')}")
            return None, f"命令执行失败: {str(detail).strip() or 'unknown'}"
        output = result.get("stdout", "") or ""
    match = _SERVER_INDEX_RE.search(output)
    if match is None:
        preview = " ".join(output.split())
        if len(preview) > 120:
            preview = preview[:117] + "..."
        return None, f"无法解析 Server Index（输出: {preview or '空'}）"
    return int(match.group(1)), ""


def _check_server_indexes(targets, run_log):
    """Query Server Index on every OS and require all values to be distinct."""
    conn = SSHOSConnector()
    observed = []
    all_ok = True
    for target in targets:
        host = str(getattr(target, "host", "") or "")
        index, error = _query_server_index(conn, target)
        if index is None:
            run_log.fail(f"错误: {host} 的 Server Index 查询失败: {error}")
            all_ok = False
            continue
        run_log.info(f"OS {host} 的 Server Index: {index}")
        observed.append((host, index))
    grouped = {}
    for host, index in observed:
        grouped.setdefault(index, []).append(host)
    for index, hosts in grouped.items():
        if len(hosts) < 2:
            continue
        run_log.fail(f"错误: OS {', '.join(hosts)} 的 Server Index 相同（{index}），"
                     f"请确认它们位于不同 Server")
        all_ok = False
    return all_ok


def _check_remote_target(conn, client, target, args, run_log):
    """Check svm_path (exists + executable) and cann_path on one target."""
    target_ip = target.host
    all_ok = True
    checks = ((args.svm_path, "svm_path", True),
              (args.cann_path, "cann_path", False))
    for check_path, label, executable in checks:
        quoted = quote(check_path)
        check_cmd = f"test -f {quoted} && echo 'EXISTS' || echo 'NOT_EXISTS'"
        if executable:
            check_cmd += (f"; chmod +x {quoted} >/dev/null 2>&1; "
                          f"test -x {quoted} && echo 'EXECUTABLE' || echo 'NOT_EXECUTABLE'")
        check_result = conn.run_command(client, target, check_cmd)
        if not check_result or check_result.get("ok") is False:
            detail = (check_result.get("error_type") or check_result.get("stderr")
                      or f"rc={check_result.get('returncode')}")
            run_log.fail(f"错误: {target_ip} 上 {label} 检查失败: {detail}")
            all_ok = False
            continue
        markers = {line.strip() for line in (check_result.get("stdout", "") or "").splitlines()
                   if line.strip()}
        if "NOT_EXISTS" in markers:
            run_log.fail(f"错误: {target_ip} 上 {label} 文件不存在 -> {check_path}")
            all_ok = False
        elif executable and "EXECUTABLE" not in markers:
            run_log.fail(f"错误: {target_ip} 上 {label} 不可执行且 chmod +x 失败 "
                         f"-> {check_path}")
            all_ok = False
        else:
            run_log.info(f"OK: {target_ip} 上 {label} 存在")
    return all_ok


def _signal_server(process, sig):
    try:
        os.killpg(os.getpgid(process.pid), sig)
    except OSError:
        if sig == signal.SIGKILL:
            process.kill()
        else:
            process.terminate()


def _stop_server(process, reader_thread):
    """Stop the local server after all clients are done."""
    deadline = time.monotonic() + SERVER_EXIT_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.2)
    _signal_server(process, signal.SIGTERM)
    reader_thread.join(timeout=SERVER_EXIT_TIMEOUT)
    if reader_thread.is_alive():
        _signal_server(process, signal.SIGKILL)
        reader_thread.join(timeout=5)


def _stop_remote_process(conn, target, remote_pid, remove_path=None):
    """Kill a remote setsid process group by its pid file."""
    pid = quote(remote_pid)
    command = (f"if [ -f {pid} ]; then p=$(cat {pid}); "
               f"kill -TERM -$p 2>/dev/null; sleep 1; "
               f"kill -KILL -$p 2>/dev/null; rm -f {pid}; fi")
    if remove_path:
        command += f"; rm -rf {quote(remove_path)}"
    conn.run_command(None, target, command)


def card_groups(cards, pairs):
    """Split card pairs into rounds where no card repeats within a round.

    Full mesh: round k pairs card i with the (i+k)%N-th selected card, so N
    rounds of N disjoint pairs cover all N*N combinations exactly once.
    -pair: greedy packing. ``cards`` is a device count or an explicit list
    (e.g. -rank 4-7).
    """
    ranks = normalized_cards(cards)
    if pairs is None:
        if not ranks:
            return []
        return [[(source, ranks[(index + shift) % len(ranks)])
                 for index, source in enumerate(ranks)]
                for shift in range(len(ranks))]
    return greedy_disjoint_sides(pairs)


def split_pair_logs(text):
    """Split captured destination output into {log_name: content}."""
    parser = PairLogParser()
    parser.feed(text)
    parser.close()
    return parser.blocks
