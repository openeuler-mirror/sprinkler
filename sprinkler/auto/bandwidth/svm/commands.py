"""SVM 测试命令构造：路径统一引用，单机/多机共用。"""

import os
import shlex

from sprinkler.auto.bandwidth.svm.binary import _binary_dir

PAIR_LOG_MARKER = "@@@SVM_LOG "
PAIR_LOG_END = "@@@SVM_END"


def quote(value):
    return shlex.quote(str(value))


def case_timeout(args):
    return max(0, int(getattr(args, "svm_timeout", 0) or 0))


def _timeout_prefix(timeout):
    return f"timeout -k 5 {int(timeout)}s " if timeout else ""


def local_case_command(args, source, destination):
    return (f"{quote(args.svm_path)} 9999 9 0 {args.cycles} st_svm_p2p_test_009 "
            f"{source} {destination} {args.dst_open_num} {args.ipc_size} {args.pg_type}")


def server_command(args):
    return (f"{quote(args.svm_path)} 9999 9 0 {args.cycles} st_svm_p2p_cs_test_server "
            f"{args.port} {args.device_num} {args.ipc_size} {args.incrememt_size} {args.op_size}")


def client_case_command(args, source, destination, source_ip):
    return (f"{quote(args.svm_path)} 9999 3 {destination} 1 st_svm_p2p_cs_test_client "
            f"{args.port} {source} {args.ipc_size} {args.incrememt_size} {args.op_size} "
            f"<<< {source_ip}")


def pair_log_name(source_ip, source, target_ip, destination):
    """Per-pair log name, e.g. 141.61.50.28-npu0-141.61.50.31-npu0.log."""
    return f"{source_ip}-npu{source}-{target_ip}-npu{destination}.log"


def local_run_script(args, groups, log_dir=None, timeout=0):
    """Local single-machine run: cd, source CANN, then grouped cases."""
    blocks = []
    for group in groups:
        lines = []
        for source, destination in group:
            command = local_case_command(args, source, destination)
            lines.append(f"echo {quote(f'执行命令: {command}')}")
            if log_dir is not None:
                log_path = quote(os.path.join(
                    str(log_dir), f"NPU{source}-NPU{destination}.log"))
                lines.append(
                    f"{{ echo {quote(f'# 命令: {command}')}; "
                    f"{_timeout_prefix(timeout)}{command}; }} 2>&1 | tee {log_path} &")
            else:
                lines.append(f"{_timeout_prefix(timeout)}{command} &")
        lines.append("wait")
        blocks.append("\n".join(lines))
    body = "\n".join(blocks)
    return (f"cd {quote(_binary_dir(args.svm_path))} && "
            f"source {quote(args.cann_path)} && \n{body}")


def server_run_script(args, remote=False):
    """Source OS server: cd + source CANN (+ exec when remote)."""
    prefix = "exec " if remote else ""
    return (f"cd {quote(_binary_dir(args.svm_path, remote=remote))} && "
            f"source {quote(args.cann_path)} && "
            f"{prefix}{server_command(args)}")


def client_script(args, groups, source_ip, target_ip, timeout=0):
    """Destination OS client script: grouped cases with per-pair temp logs."""
    blocks = [
        'tmp=$(mktemp -d /tmp/svm_bandwidth.XXXXXX) || tmp=/tmp/svm_bandwidth_$$',
        'trap \'rm -rf "$tmp"\' EXIT',
        f"cd {quote(_binary_dir(args.svm_path, remote=True))} || exit 1",
        f"source {quote(args.cann_path)} || exit 2",
    ]
    for group in groups:
        lines = []
        for source, destination in group:
            lines.append(
                f'echo "源端ip={source_ip}, 源端devid={source}, 目的端devid={destination}，'
                f'size={args.ipc_size}，incrememt_size={args.incrememt_size}，'
                f'op_size={args.op_size} "')
            name = pair_log_name(source_ip, source, target_ip, destination)
            lines.append(
                f"{_timeout_prefix(timeout)}"
                f"{client_case_command(args, source, destination, source_ip)} "
                f'> "$tmp/{name}" 2>&1 &')
        lines.append("wait")
        for source, destination in group:
            name = pair_log_name(source_ip, source, target_ip, destination)
            lines.append(
                f'if [ -f "$tmp/{name}" ]; then\n'
                f'    echo "{PAIR_LOG_MARKER}{name}"\n'
                f'    cat "$tmp/{name}"\n'
                f'    echo "{PAIR_LOG_END}"\n'
                'fi')
        blocks.append("\n".join(lines))
    return "\n".join(blocks)
