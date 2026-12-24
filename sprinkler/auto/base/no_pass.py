"""
SSH免密配置模块 - Python实现
实现多设备对的SSH免密登录配置
"""
import io
import os
import shlex
import datetime
import posixpath
import threading
from contextlib import redirect_stdout
from pathlib import Path
from typing import List

from sprinkler.cli_adapter import request_from_args
from sprinkler.concurrency import run_parallel
from sprinkler.connect.targets import local_target
from sprinkler.execution import RunRequest, RunResult, register_feature, run_feature
from sprinkler.utils.ssh_probe import SSH_PROBE_OPTIONS, probe_many
from sprinkler.utils.utils import positive_int_or_default

# 免密最终总是配置给 root：非 root 登录只用于 su 到 root 写公钥。
SSH_TARGET_USER = "root"
SSH_LOGIN_USER = "HwHiAiUser"


def config_file_path() -> Path:
    """配置路径：root 使用 /root/.sprinkler/config.conf，其他用户使用 ~/.sprinkler/config.conf。"""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return Path("/root/.sprinkler/config.conf")
    return Path.home() / ".sprinkler" / "config.conf"


def npu_aliases() -> List[str]:
    """从 ~/.ssh/config 读取 no-pass 写入的 npu<N> 别名，缺失时按 8 卡兜底。"""
    aliases = []
    try:
        for line in (Path.home() / ".ssh" / "config").read_text(
                encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Host "):
                aliases.extend(t for t in line.split()[1:]
                               if t.startswith("npu") and t[3:].isdigit())
    except OSError:
        pass
    return sorted(set(aliases), key=lambda a: int(a[3:])) or [f"npu{i}" for i in range(8)]


def probe_npu_aliases() -> List[tuple]:
    """并行探测所有 npu 别名，按卡号返回 [(alias, ok, reason)]。"""
    return probe_many(npu_aliases())


def _is_ipv6(s: str) -> bool:
    if not s:
        return False
    if "::" in s:
        return True
    if s.count(".") == 3 and s.count(":") == 1:
        return False
    return ":" in s


def _normalize_ipv6(s: str) -> str:
    if not s:
        return s
    if s.count(".") == 3 and s.count(":") == 1:
        return s[1:] if s.startswith(":") else s
    # 兼容纯hex EID: 无冒号时每4位补冒号成IPv6形式。
    # 16位(如 0000000100000002 -> 0000:0001:0000:0002)与32位EID(如 00000000007f020000100000df2a6b01 -> 0000:0000:007f:0200:0010:0000:df2a:6b01)
    if ":" not in s and len(s) in (16, 32) and all(c in "0123456789abcdefABCDEF" for c in s):
        return ':'.join(s[i:i+4] for i in range(0, len(s), 4))
    return s


_ENC_PREFIX = "ENC:"

_CONFIG_HEADER = [
    "# 密码以密文保存，可通过 sprinkler -no-pass -showpw 查看明文\n",
    "# 可直接改为明文密码，或通过 -hwpw/-rtpw 传参修改\n",
]


def _save_config(config_file: Path, updates: dict):
    """把 updates 中的字段以密文写入配置；保留其他已有字段，缺失则补注释头。"""
    from sprinkler.auto.base._defaults import encode_password

    lines = []
    if config_file.exists():
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                lines = f.readlines()
        except Exception:
            lines = []

    pending = dict(updates)
    for i, line in enumerate(lines):
        key = line.split('=', 1)[0].strip() if '=' in line else None
        if key in pending:
            lines[i] = f"{key}={_ENC_PREFIX}{encode_password(pending.pop(key))}\n"
    for key, value in pending.items():
        lines.append(f"{key}={_ENC_PREFIX}{encode_password(value)}\n")

    if not (lines and lines[0].startswith("# 密码以密文保存")):
        lines = _CONFIG_HEADER + lines

    config_file.parent.mkdir(parents=True, exist_ok=True)
    with open(config_file, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    try:
        config_file.chmod(0o600)
    except OSError:
        pass


def _read_config(config_file: Path) -> dict:
    """一次性读取并解密配置，兼容旧的明文值。"""
    from sprinkler.auto.base._defaults import decode_password

    values = {}
    if config_file.exists():
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith('#') or '=' not in line:
                        continue
                    key, value = line.split('=', 1)
                    value = value.strip()
                    if value.startswith(_ENC_PREFIX):
                        value = decode_password(value[len(_ENC_PREFIX):])
                    if value:
                        values[key.strip()] = value
        except Exception:
            pass
    return values


def _load_shared_no_pass_credentials(hwpw, rtpw):
    """Load/update the same local config local and remote runs both use."""
    from sprinkler.auto.base._defaults import get_default_passwords

    default_password, default_root_password = get_default_passwords()
    config_file = config_file_path()
    updates = {}
    if hwpw:
        updates["HwPassword"] = hwpw
    if rtpw:
        updates["RootPassword"] = rtpw
    if not config_file.exists():
        updates.setdefault("HwPassword", default_password)
        updates.setdefault("RootPassword", default_root_password)
    if updates:
        _save_config(config_file, updates)
    values = _read_config(config_file)
    return (config_file, values.get("HwPassword", default_password),
            values.get("RootPassword", default_root_password))


def _node_pairs(target, request):
    if target.is_local:
        from sprinkler.config.host_device_pairs import get_host_and_device_pairs
        return dict(get_host_and_device_pairs())
    from sprinkler.auto.bandwidth.planning.eid_pairs import collect_target_snapshot

    snapshot = collect_target_snapshot(target, request)
    pairs = {}
    for entry in (snapshot.inventory or {}).get("ranks") or []:
        try:
            rank = int(entry.get("rank"))
        except (TypeError, ValueError):
            continue
        candidate = snapshot.host_device_pairs.get(rank)
        if candidate is None:
            candidate = snapshot.host_device_pairs.get(entry.get("device_id"))
        if candidate and len(candidate) >= 2:
            pairs[rank] = candidate
    return pairs


def _ssh_config_text(text, host_alias, target_ip, source_ip, key_file):
    """Replace one npu alias in an SSH config and return the new text."""
    new_lines = []
    skip = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith(f"Host {host_alias} ") or stripped == f"Host {host_alias}":
            skip = True
        elif skip and line.strip() == "":
            skip = False
            continue
        elif skip and not line.startswith(" "):
            skip = False
        if not skip:
            new_lines.append(line)
    text = "".join(new_lines)

    address_family = "inet6" if _is_ipv6(target_ip) else "inet"
    bind_address = f"    BindAddress {source_ip}\n" if _is_ipv6(target_ip) else ""
    host_match = f"{host_alias} {target_ip}"
    entry = f"""
Host {host_match}
    HostName {target_ip}
    User {SSH_TARGET_USER}
    IdentityFile {key_file}
{bind_address}    AddressFamily {address_family}
    IdentitiesOnly yes
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
"""
    return text + entry


def _setup_node_key(node, host_alias, target_ip, source_ip, username,
                    root_password, pub_key_content, askpass_path):
    """Install one root public key through the CPU OS's own ssh client."""
    import base64

    root_script_path = f"/tmp/sprinkler_nopass_root_{host_alias}_{os.getpid()}.sh"
    quoted_key = shlex.quote(pub_key_content)
    root_script = "\n".join([
        "#!/bin/sh",
        "set -e",
        "mkdir -p /root/.ssh",
        "chmod 700 /root/.ssh",
        f"(grep -qF {quoted_key} /root/.ssh/authorized_keys 2>/dev/null || "
        f"printf '%s\\n' {quoted_key} >> /root/.ssh/authorized_keys)",
        "chmod 600 /root/.ssh/authorized_keys",
        "sed -i 's/^#*PermitRootLogin.*/PermitRootLogin yes/' /etc/ssh/sshd_config",
        "sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config",
        "sshd -t",
        "reloaded=0",
        "for unit in sshd ssh; do "
        "systemctl reload \"$unit\" >/dev/null 2>&1 && reloaded=1 && break; done",
        "if [ \"$reloaded\" = 0 ]; then "
        "pid=$(cat /run/sshd.pid 2>/dev/null); "
        "if [ -n \"$pid\" ] && kill -HUP \"$pid\"; then reloaded=1; fi; fi",
        "[ \"$reloaded\" = 1 ]",
        "sshd -T 2>/dev/null | grep -qi '^permitrootlogin yes'",
        "sshd -T 2>/dev/null | grep -qi '^passwordauthentication yes'",
    ]) + "\n"
    inner_b64 = base64.b64encode(root_script.encode("utf-8")).decode("ascii")
    outer = "\n".join([
        "#!/bin/sh",
        "umask 077",
        f"printf %s {shlex.quote(inner_b64)} | base64 -d > {shlex.quote(root_script_path)} || exit 1",
        f"chmod 700 {shlex.quote(root_script_path)} || exit 1",
        (f"sh {shlex.quote(root_script_path)}" if username == SSH_TARGET_USER else
         f"printf '%s\\n' {shlex.quote(root_password)} | "
         f"su - root -c {shlex.quote('sh ' + root_script_path)}"),
        "rc=$?",
        f"rm -f {shlex.quote(root_script_path)}",
        "exit $rc",
    ]) + "\n"

    ssh_argv = ["ssh"]
    if _is_ipv6(target_ip):
        ssh_argv += ["-b", source_ip]
    ssh_argv += [
        "-o", "ConnectTimeout=10",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR",
        "-o", "PubkeyAuthentication=no",
        "-o", "PreferredAuthentications=password,keyboard-interactive",
        "-o", "NumberOfPasswordPrompts=1",
        f"{username}@{target_ip}", "sh", "-s",
    ]
    env_prefix = (f"SSH_ASKPASS={shlex.quote(askpass_path)} SSH_ASKPASS_REQUIRE=force "
                  f"DISPLAY=:0 ")
    command = env_prefix + shlex.join(ssh_argv)
    rc, out, err = node.run_input(command, outer, timeout=30)
    if rc == 0:
        print("已写入root公钥并放开root登录")
        return True
    detail = (err or out or "").strip().splitlines()
    print("SSH连接失败: {}".format(detail[-1] if detail else f"rc={rc}"))
    return False


def _configure_no_pass_node(request, target, node, password, root_password):
    pairs = _node_pairs(target, request)
    total = len(pairs)
    jobs = int(request.options.get("jobs") or 8)
    workers = max(1, min(jobs, total or 1))
    print(f"[{target.label()}] 开始配置: {total} 对")
    print(f"并发数: {workers}")
    if not total:
        message = f"{target.host}: no host/device pair"
        print("失败: 没有可配置的 host/device pair")
        return False, [message]

    ssh_dir = posixpath.join(node.home, ".ssh")
    config_path = posixpath.join(ssh_dir, "config")
    key_file = posixpath.join(ssh_dir, "id_ed25519_ipv6")
    for path in (config_path, key_file, key_file + ".pub"):
        node.remove(path)
    node.mkdir(ssh_dir)
    rc, _out, err = node.run(shlex.join(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", key_file]), 15)
    if rc != 0:
        print(f"SSH密钥准备失败: {err or rc}")
        return False, [f"{target.host}: ssh-keygen failed: {err or rc}"]
    pub_key = node.read_text(key_file + ".pub")
    if not pub_key:
        print("SSH密钥准备失败: 公钥读取失败")
        return False, [f"{target.host}: public key missing"]
    pub_key = pub_key.strip()

    entries = []
    ssh_config_text = ""
    for idx, (rank, raw) in enumerate(sorted(pairs.items()), 1):
        source_ip = str(raw[0] or "").strip()
        target_ip = str(raw[1] or "").strip()
        host_alias = f"npu{rank}"
        if source_ip and not _is_ipv6(source_ip):
            source_ip = _normalize_ipv6(source_ip)
        if target_ip and not _is_ipv6(target_ip):
            target_ip = _normalize_ipv6(target_ip)
        valid = bool(source_ip and target_ip)
        if valid:
            ssh_config_text = _ssh_config_text(
                ssh_config_text, host_alias, target_ip, source_ip, key_file)
        entries.append({"idx": idx, "host_alias": host_alias,
                        "source_ip": source_ip, "target_ip": target_ip,
                        "valid": valid})
    if ssh_config_text:
        node.write_text(config_path, ssh_config_text, 0o600)

    print_lock = threading.Lock()

    def report(payload):
        with print_lock:
            print(payload["line"], flush=True)
        return payload

    def process_pair(entry):
        idx = entry["idx"]
        host_alias = entry["host_alias"]
        prefix = (f"[{idx}/{total}] {host_alias} "
                  f"{entry['source_ip'] or '-'} -> {entry['target_ip'] or '-'}")
        if not entry["valid"]:
            return report({"kind": "ssh_fail", "host": host_alias,
                           "line": f"{prefix}  跳过(无效IP)"})
        try:
            check = shlex.join(["ssh", *SSH_PROBE_OPTIONS, "-o", "ConnectTimeout=5",
                                host_alias, "true"])
            rc, _out, _err = node.run(check, 8)
            if rc == 0:
                return report({"kind": "ssh_success",
                               "line": f"{prefix}  已配置"})
            target_ip = entry["target_ip"]
            source_ip = entry["source_ip"]
            if _is_ipv6(target_ip):
                ping_args = ["ping6", "-c", "3", "-W", "2", "-w", "3", target_ip,
                             "-I", source_ip]
            else:
                ping_args = ["ping", "-c", "3", "-W", "2", "-w", "3", target_ip]
            rc, _out, _err = node.run(shlex.join(ping_args), 5)
            if rc != 0:
                return report({"kind": "ping_fail", "host": host_alias,
                               "pair": f"{source_ip}->{target_ip}",
                               "line": f"{prefix}  失败(Ping不通)"})
            if _setup_node_key(node, host_alias, target_ip, source_ip,
                               SSH_LOGIN_USER, root_password, pub_key, askpass_path):
                return report({"kind": "ssh_success", "line": f"{prefix}  成功"})
            return report({"kind": "ssh_fail", "host": host_alias,
                           "line": f"{prefix}  失败(SSH配置)"})
        except Exception as exc:
            return report({"kind": "ssh_fail", "host": host_alias,
                           "line": f"{prefix}  失败(处理异常: {exc})"})

    askpass_path = f"/tmp/sprinkler_nopass_askpass_{os.getpid()}.sh"
    askpass_script = "#!/bin/sh\nprintf '%s\\n' {}\n".format(shlex.quote(password))
    try:
        node.write_text(askpass_path, askpass_script, 0o700)
        results = run_parallel(entries, process_pair, workers=workers,
                               label="no-pass")
    finally:
        node.remove(askpass_path)

    ssh_success = sum(1 for item in results if item["kind"] == "ssh_success")
    ssh_fail = sum(1 for item in results if item["kind"] == "ssh_fail")
    ping_fail = sum(1 for item in results if item["kind"] == "ping_fail")
    fail_hosts = [item["host"] for item in results if item["kind"] == "ssh_fail"]
    ping_fail_pairs = [item["pair"] for item in results if item["kind"] == "ping_fail"]
    print(f"汇总: 总{total} SSH成功{ssh_success} SSH失败{ssh_fail} Ping失败{ping_fail}")
    if fail_hosts:
        print("SSH失败: " + ", ".join(fail_hosts))
    if ping_fail_pairs:
        print("Ping失败: " + ", ".join(ping_fail_pairs))
    errors = [f"{target.host}: {item} failed" for item in fail_hosts + ping_fail_pairs]
    return ssh_success == total, errors


def no_pass_check(args):
    """Compatibility entry point; returns ``(ok, errors)`` and prints the output."""
    try:
        # The helper existed before remote targets were supported. Existing
        # callers use it to make the controller's own NPUs passwordless.
        request = RunRequest(
            feature="no_pass",
            targets=(local_target("cpu_os"),),
            options={name: getattr(args, name) for name in NO_PASS_OPTIONS
                     if hasattr(args, name)},
            parallel=positive_int_or_default(
                getattr(args, "parallel", None), 8, "-parallel"),
            timeout=positive_int_or_default(
                getattr(args, "timeout", None), 60, "-timeout"),
            connect_timeout=positive_int_or_default(
                getattr(args, "connect_timeout", None), 4, "-connect-timeout"),
        )
        result = run_feature(request)
    except Exception as exc:
        print(f"error: {exc}")
        return False, [str(exc)]
    output = (result.data or {}).get("output") or ""
    if output:
        print(output, end="")
    for error in result.errors:
        print(f"error: {error}")
    return result.ok, list(result.errors)


# 便于直接 from sprinkler.auto.base.no_pass import no_pass 使用装饰器
from sprinkler.auto.base.no_pass_hook import no_pass  # noqa: E402,F401


NO_PASS_OPTIONS = ("hwpw", "rtpw", "showpw", "jobs")


def _request_from_args(args):
    return request_from_args(args, "no_pass", options={
        name: getattr(args, name) for name in NO_PASS_OPTIONS
        if hasattr(args, name)
    })


@register_feature(
    "no_pass", target_type="cpu_os", supports_local=True,
    option_names=NO_PASS_OPTIONS, connection_type="ssh_os")
def _no_pass_request(request, run_log=None):
    from sprinkler.connect.node_session import open_node_session

    output = io.StringIO()
    errors = []
    overall_ok = True
    with redirect_stdout(output):
        hwpw = str(request.options.get("hwpw") or "")
        rtpw = str(request.options.get("rtpw") or "")
        config_file, password, root_password = _load_shared_no_pass_credentials(hwpw, rtpw)
        if request.options.get("showpw"):
            ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"{ts} - 密码配置: {config_file}")
            print(f"{ts} - HwPassword: {password}")
            print(f"{ts} - RootPassword: {root_password}")
        elif not password:
            print("错误: 用户名和密码不能为空")
            overall_ok = False
            errors.append("no_pass: 用户名和密码不能为空")
        else:
            print(f"密码配置: {config_file}")
            for target in request.targets:
                try:
                    with open_node_session(target, request) as node:
                        ok, target_errors = _configure_no_pass_node(
                            request, target, node, password, root_password)
                except Exception as exc:
                    ok, target_errors = False, [f"{target.host}: {exc}"]
                    print(f"[FAIL] {target.host}: {exc}")
                overall_ok = overall_ok and ok
                errors.extend(target_errors)
    return RunResult(feature=request.feature, ok=overall_ok,
                     data={"output": output.getvalue()}, errors=errors)


def no_pass_request_execute(args):
    try:
        request = _request_from_args(args)
        result = run_feature(request)
    except Exception as exc:
        print(f"error: {exc}")
        return 1
    output = (result.data or {}).get("output") or ""
    if output:
        print(output, end="")
    for error in result.errors:
        print(f"error: {error}")
    return 0 if result.ok else 1
