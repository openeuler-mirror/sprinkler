"""
SSH免密配置模块 - Python实现
实现多设备对的SSH免密登录配置
"""
import io
import os
import shlex
import socket
import subprocess
import sys
import datetime
import posixpath
import threading
from contextlib import redirect_stdout
from pathlib import Path
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import List, Optional

from sprinkler.cli_adapter import request_from_args
from sprinkler.concurrency import run_parallel
from sprinkler.execution import RunResult, register_feature, run_feature
from sprinkler.logging import Colors
from sprinkler.utils.ssh_probe import SSH_PROBE_OPTIONS, probe_many, probe_ssh
from sprinkler.utils.utils import default_log_root

# 免密最终总是配置给 root：非 root 登录只用于 su 到 root 写公钥。
SSH_TARGET_USER = "root"
SSH_LOGIN_USER = "HwHiAiUser"


@dataclass
class SSHConfig:
    """SSH配置数据结构"""
    user: str
    password: str
    root_password: str = ""
    ssh_dir: Path = field(default_factory=lambda: Path.home() / ".ssh")
    results_dir: Path = field(default_factory=lambda: default_log_root() / "no_pass")


@dataclass
class ProcessResult:
    """处理结果统计"""
    total_count: int = 0
    ping_success_count: int = 0
    ping_fail_count: int = 0
    ssh_success_count: int = 0
    ssh_fail_count: int = 0
    ping_fail_pairs: List[str] = field(default_factory=list)
    ssh_success_hosts: List[str] = field(default_factory=list)
    ssh_fail_hosts: List[str] = field(default_factory=list)

def config_file_path() -> Path:
    """配置路径：root 使用 /root/.sprinkler/config.conf，其他用户使用 ~/.sprinkler/config.conf。"""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return Path("/root/.sprinkler/config.conf")
    return Path.home() / ".sprinkler" / "config.conf"


def quick_ssh_check(host_alias: str) -> bool:
    """仅密钥方式探测一次 ssh <host_alias>，不触发密码交互。"""
    return probe_ssh(host_alias)[0]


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


def all_npu_ready() -> bool:
    """并行探测所有 npu 别名，全部可免密登录才返回 True。"""
    return all(ok for _, ok, _ in probe_npu_aliases())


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


class NoPassConfigurator:
    """SSH免密配置器"""

    def __init__(self, config: SSHConfig):
        self.config = config
        self.result = ProcessResult()
        self.results_file = self._init_results_file()
        self.key_file = Path.home() / ".ssh" / "id_ed25519_ipv6"
        self.verbose = False
        self.total_pairs = 0
        self.key_ok = False
        self.jobs = 8
        self._lock = threading.RLock()
        self._tls = threading.local()

    def _init_results_file(self) -> Path:
        """初始化结果文件"""
        self.config.results_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        return self.config.results_dir / f"nopass_{timestamp}.log"

    def _log(self, message: str, print_console: bool = True, color: str = ""):
        """记录日志"""
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_line = f"{timestamp} - {message}"

        with self._lock:
            with open(self.results_file, 'a', encoding='utf-8') as f:
                f.write(log_line + '\n')

            if print_console and self.verbose:
                buf = getattr(self._tls, "console", None)
                if buf is not None:
                    buf.append((log_line, color))
                elif color:
                    print(f"{color}{log_line}{Colors.RESET}")
                else:
                    print(log_line)

    def _report(self, message: str, color: str = ""):
        """控制台精简输出：带时间戳，同时写入结果日志。"""
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_line = f"{timestamp} - {message}"

        with self._lock:
            with open(self.results_file, 'a', encoding='utf-8') as f:
                f.write(log_line + '\n')

            buf = getattr(self._tls, "console", None)
            if buf is not None:
                buf.append((log_line, color))
            elif color:
                print(f"{color}{log_line}{Colors.RESET}")
            else:
                print(log_line)

    def _password_hint(self, host_alias: str, root: bool = False):
        """密码相关失败时提示手动验证并重新传参。"""
        who = "root 密码" if root else "密码"
        self._report(
            f"提示: {who}可能不正确。请手动执行 "
            f"ssh {self.config.user}@{host_alias} 验证密码，"
            f"确认后通过 -hwpw/-rtpw 传入正确密码",
            color=Colors.YELLOW,
        )

    def _ensure_ssh_key(self) -> bool:
        """确保SSH密钥存在"""
        if self.key_file.exists():
            self._log(f"密钥已存在: {self.key_file}")
            return True

        self._log(f"生成ed25519密钥: {self.key_file}")
        try:
            subprocess.run(
                ['ssh-keygen', '-t', 'ed25519', '-N', '', '-f', str(self.key_file)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            self._log("密钥生成成功", color=Colors.GREEN)
            return True
        except subprocess.CalledProcessError:
            self._log("密钥生成失败", color=Colors.RED)
            return False

    def _add_ssh_config_entry(self, host_alias: str, target_ip: str,
                               source_ip: str):
        """添加SSH配置条目"""
        ssh_config = self.config.ssh_dir / "config"
        self.config.ssh_dir.mkdir(parents=True, exist_ok=True)
        ssh_config.touch(exist_ok=True)

        self._remove_ssh_config_entry(host_alias, target_ip)

        address_family = "inet6" if _is_ipv6(target_ip) else "inet"
        # IPv6 需要显式指定源地址/接口; IPv4 交给系统自动路由(避免强制错误源IP导致连不上)
        bind_address = f"    BindAddress {source_ip}\n" if _is_ipv6(target_ip) else ""
        # 打流(npu_os_command)用裸IP/EID ssh root@<target_ip> 直连, 把目标地址挂到别名同一块,
        # 使裸地址也能继承同套 IdentityFile(及IPv6的 BindAddress/AddressFamily) 配置。
        host_match = f"{host_alias} {target_ip}"

        config_entry = f"""
Host {host_match}
    HostName {target_ip}
    User {SSH_TARGET_USER}
    IdentityFile {self.key_file}
{bind_address}    AddressFamily {address_family}
    IdentitiesOnly yes
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
"""

        with open(ssh_config, 'a', encoding='utf-8') as f:
            f.write(config_entry)

        ssh_config.chmod(0o600)
        self._log(f"写入ssh config: Host {host_alias}")

    def _remove_ssh_config_entry(self, host_alias: str, target_ip: str):
        """移除SSH配置条目"""
        ssh_config = self.config.ssh_dir / "config"
        if not ssh_config.exists():
            return

        with open(ssh_config, 'r', encoding='utf-8') as f:
            lines = f.readlines()

        new_lines = []
        skip = False
        for line in lines:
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

        with open(ssh_config, 'w', encoding='utf-8') as f:
            f.writelines(new_lines)

    def _quick_ssh_check(self, host_alias: str) -> bool:
        """快速检查SSH连接"""
        return quick_ssh_check(host_alias)

    def _setup_ssh(self, host_alias: str, target_ip: str, source_ip: str) -> bool:
        """使用paramiko配置SSH免密，将公钥追加到远端authorized_keys"""
        import paramiko

        user_host = f"{SSH_TARGET_USER}@{host_alias}"
        if self.config.user != SSH_TARGET_USER:
            self._log(f"登录用户: {self.config.user}")
        self._log(f"配置SSH免密: {user_host}")

        pub_key_path = Path(str(self.key_file) + ".pub")
        if not pub_key_path.exists():
            self._log(f"公钥文件不存在: {pub_key_path}", color=Colors.RED)
            return False
        pub_key_content = pub_key_path.read_text(encoding="utf-8").strip()

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            family = socket.AF_INET6 if _is_ipv6(target_ip) else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(5)
            # IPv6 需要显式指定源地址/接口; IPv4 交由系统自动路由(避免强制错误源IP导致超时)
            if _is_ipv6(target_ip):
                sock.bind((source_ip, 0))
            sock.connect((target_ip, 22))

            client.connect(
                hostname=target_ip,
                port=22,
                username=self.config.user,
                password=self.config.password,
                timeout=5,
                auth_timeout=5,
                look_for_keys=False,
                allow_agent=False,
                sock=sock,
            )
        except paramiko.AuthenticationException:
            self._log("认证失败: 密码错误", color=Colors.RED)
            self._password_hint(host_alias, root=False)
            client.close()
            return False
        except paramiko.SSHException as e:
            self._log(f"SSH连接失败: {e}", color=Colors.RED)
            client.close()
            return False
        except (OSError, TimeoutError) as e:
            self._log(f"网络连接失败: {e}", color=Colors.RED)
            client.close()
            return False

        try:
            need_su = self.config.user != SSH_TARGET_USER
            if need_su and not self.config.root_password:
                self._log("缺少root密码(root_password)，无法su切root写公钥", color=Colors.RED)
                self._password_hint(host_alias, root=True)
                return False

            if need_su:
                # 非root登录(如HwHiAiUser): 逐条exec_command执行, 每条都是
                # `echo 密码 | su - root -c '<简单命令>'`, 命令体简单以避免引号嵌套问题。
                def su_run(cmd_body, timeout=15):
                    cmd = (f"echo {shlex.quote(self.config.root_password)} | "
                           f"su - root -c {shlex.quote(cmd_body)}")
                    _, so, se = client.exec_command(cmd, timeout=timeout)
                    rc = so.channel.recv_exit_status()
                    return rc, se.read().decode("utf-8", errors="replace").strip()

                # 1) 写公钥 + 放开root登录合并为一次 su，减少一次 PAM 认证
                setup_root = (
                    "mkdir -p /root/.ssh && chmod 700 /root/.ssh && "
                    f"(grep -qF '{pub_key_content}' /root/.ssh/authorized_keys 2>/dev/null || "
                    f"echo '{pub_key_content}' >> /root/.ssh/authorized_keys) && "
                    "chmod 600 /root/.ssh/authorized_keys && "
                    "sed -i 's/^#*PermitRootLogin.*/PermitRootLogin yes/' /etc/ssh/sshd_config && "
                    "sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config"
                )
                rc, err = su_run(setup_root)
                if rc != 0:
                    self._log(f"写入root公钥/放开root登录失败: {err or rc}", color=Colors.RED)
                    self._password_hint(host_alias, root=True)
                    return False

                # 让新配置生效(pkill -HUP sshd)。HUP可能扰动当前连接, 忽略其返回与输出。
                su_run("pkill -HUP sshd 2>/dev/null; true")

                self._log("已写入root公钥并放开root登录", color=Colors.GREEN)
                return True
            else:
                # root登录: 直接写密钥即可
                cmd = (
                    f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
                    f"grep -qF '{pub_key_content}' ~/.ssh/authorized_keys 2>/dev/null || "
                    f"echo '{pub_key_content}' >> ~/.ssh/authorized_keys && "
                    f"chmod 600 ~/.ssh/authorized_keys"
                )
                _, stdout, stderr = client.exec_command(cmd, timeout=8)
                exit_code = stdout.channel.recv_exit_status()
                if exit_code == 0:
                    self._log("公钥写入成功", color=Colors.GREEN)
                    return True
                else:
                    err_msg = stderr.read().decode("utf-8", errors="replace").strip()
                    self._log(f"公钥写入失败: {err_msg}", color=Colors.RED)
                    return False
        except paramiko.SSHException as e:
            self._log(f"执行远程命令失败: {e}", color=Colors.RED)
            return False
        finally:
            client.close()

    def _process_pair(self, idx, dev_id, source_ip, target_ip):
        """处理单个设备对，收集输出供主线程按卡号顺序打印。"""
        messages = []
        self._tls.console = messages
        try:
            host_alias = f"npu{dev_id}"
            prefix = (f"[{idx}/{self.total_pairs or '?'}] "
                      f"{host_alias} {source_ip or '-'} -> {target_ip or '-'}")

            self._log("=" * 50, print_console=False)
            self._log(f"处理第 {idx} 对 (Pair{dev_id})", print_console=False)
            self._log(f"源IP: {source_ip}, 目的IP: {target_ip}", print_console=False)

            if not source_ip or not target_ip:
                self._log(f"跳过无效对: {source_ip} -> {target_ip}", print_console=False)
                self._report(f"{prefix}  跳过(无效IP)", color=Colors.YELLOW)
                return messages

            if not self.key_ok:
                self._report(f"{prefix}  失败(密钥)", color=Colors.RED)
                return messages

            with self._lock:
                self._add_ssh_config_entry(host_alias, target_ip, source_ip)

            if self._quick_ssh_check(host_alias):
                self._log("SSH已配置，跳过", print_console=False)
                with self._lock:
                    self.result.ssh_success_count += 1
                    self.result.ssh_success_hosts.append(
                        f"{SSH_TARGET_USER}@{host_alias}|Pair{dev_id}"
                    )
                self._report(f"{prefix}  已配置", color=Colors.GREEN)
                return messages

            self._log("快速ping检查...", print_console=False)

            if _is_ipv6(target_ip):
                ping_cmd = ['ping6', '-c', '3', '-W', '2', '-w', '3', target_ip, '-I', source_ip]
            else:
                ping_cmd = ['ping', '-c', '3', '-W', '2', '-w', '3', target_ip]
            try:
                subprocess.run(
                    ping_cmd,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5
                )
                self._log("网络连通", print_console=False)
                with self._lock:
                    self.result.ping_success_count += 1

                if self._setup_ssh(host_alias, target_ip, source_ip):
                    with self._lock:
                        self.result.ssh_success_count += 1
                        self.result.ssh_success_hosts.append(
                            f"{SSH_TARGET_USER}@{host_alias}|npu{dev_id}"
                        )
                    self._report(f"{prefix}  成功", color=Colors.GREEN)
                else:
                    with self._lock:
                        self.result.ssh_fail_count += 1
                        self.result.ssh_fail_hosts.append(
                            f"{SSH_TARGET_USER}@{host_alias}|npu{dev_id}"
                        )
                    self._report(f"{prefix}  失败(SSH配置)", color=Colors.RED)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                self._log("网络不通", print_console=False)
                with self._lock:
                    self.result.ping_fail_count += 1
                    self.result.ping_fail_pairs.append(
                        f"{source_ip}->{target_ip}|npu{dev_id}"
                    )
                self._report(f"{prefix}  失败(Ping不通)", color=Colors.RED)
        except Exception as e:
            messages.append((f"处理异常: {e}", Colors.RED))
            return messages
        finally:
            self._tls.console = None
        return messages

    def _show_summary(self):
        """显示结果汇总"""
        r = self.result
        self._report(f"汇总: 总{r.total_count} SSH成功{r.ssh_success_count} "
                  f"SSH失败{r.ssh_fail_count} Ping失败{r.ping_fail_count}")
        if r.ssh_fail_hosts:
            hosts = [h.split('|', 1)[0] for h in r.ssh_fail_hosts]
            self._report(f"SSH失败: {', '.join(hosts)}", color=Colors.RED)
        if r.ping_fail_pairs:
            pairs = [p.split('|', 1)[0] for p in r.ping_fail_pairs]
            self._report(f"Ping失败: {', '.join(pairs)}", color=Colors.RED)

    def _cleanup_old_keys(self):
        """清理旧的SSH密钥和配置文件"""
        files_to_remove = [
            self.config.ssh_dir / "config",
            self.key_file,
            Path(str(self.key_file) + ".pub"),
        ]
        for f in files_to_remove:
            if f.exists():
                try:
                    f.unlink()
                    self._log(f"已删除: {f}")
                except OSError as e:
                    self._log(f"删除失败: {f} ({e})", color=Colors.RED)

    def run(self):
        """执行免密配置"""
        from sprinkler.config.host_device_pairs import get_host_and_device_pairs

        self._cleanup_old_keys()
        host_and_device_pairs = get_host_and_device_pairs()
        self.total_pairs = len(host_and_device_pairs)
        self._log(f"开始时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                  print_console=False)
        self._log("开始批量配置...", print_console=False)
        if not self._ensure_ssh_key():
            self._report("失败: SSH密钥准备失败", color=Colors.RED)
            return
        self.key_ok = True
        self._report(f"开始配置: {self.total_pairs} 对")

        pairs = []
        for idx, dev_id in enumerate(host_and_device_pairs.keys(), 1):
            pair = host_and_device_pairs[dev_id]
            source_ip, target_ip = pair[0], pair[1]
            if source_ip and not _is_ipv6(source_ip):
                source_ip = _normalize_ipv6(source_ip)
            if target_ip and not _is_ipv6(target_ip):
                target_ip = _normalize_ipv6(target_ip)
            pairs.append((idx, dev_id, source_ip, target_ip))

        self.result.total_count = len(pairs)
        workers = max(1, min(self.jobs, len(pairs) or 1))
        self._report(f"并发数: {workers}")

        def process_one(pair):
            try:
                return self._process_pair(*pair)
            except Exception as e:
                return [(f"处理异常: {e}", Colors.RED)]

        # 按提交顺序（卡号从小到大）处理并打印
        for messages in run_parallel(
                pairs, process_one, workers=workers, label="no-pass"):
            for line, color in messages:
                if color:
                    print(f"{color}{line}{Colors.RESET}")
                else:
                    print(line)

        self._show_summary()
        self._report(f"完整日志: {self.results_file}")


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


def no_pass_check(args):
    """免密配置入口函数，返回 ``(ok, errors)``。"""
    hwpw = (getattr(args, "hwpw", "") or "") if args is not None else ""
    rtpw = (getattr(args, "rtpw", "") or "") if args is not None else ""

    user = SSH_LOGIN_USER
    config_file, password, root_password = _load_shared_no_pass_credentials(hwpw, rtpw)

    if not user or not password:
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"{ts} - 错误: 用户名和密码不能为空")
        return False, ["用户名和密码不能为空"]

    # 非root登录时需要root密码, 用于su切到root把公钥写入 /root/.ssh/authorized_keys
    if user == SSH_TARGET_USER:
        root_password = ""

    if getattr(args, "showpw", False):
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"{ts} - 密码配置: {config_file}")
        print(f"{ts} - HwPassword: {password}")
        print(f"{ts} - RootPassword: {root_password}")
        return True, []

    known_hosts = Path.home() / ".ssh" / "known_hosts"
    if known_hosts.exists():
        try:
            with open(known_hosts, 'r', encoding='utf-8') as f:
                lines = [line for line in f if not line.startswith('|1|')]
            with open(known_hosts, 'w', encoding='utf-8') as f:
                f.writelines(lines)
        except Exception:
            pass
    
    config = SSHConfig(user=user, password=password, root_password=root_password)
    configurator = NoPassConfigurator(config)
    configurator.jobs = getattr(args, "jobs", 8) or 8
    configurator._report(f"密码配置: {config_file}", color=Colors.GREEN)
    configurator.run()
    result = configurator.result
    errors = []
    if not configurator.key_ok:
        errors.append("SSH密钥准备失败")
    elif result.total_count == 0:
        errors.append("未找到可配置的 host/device pair")
    else:
        if result.ssh_fail_count:
            errors.append(f"SSH配置失败 {result.ssh_fail_count} 对")
        if result.ping_fail_count:
            errors.append(f"Ping失败 {result.ping_fail_count} 对")
        if (result.ssh_success_count != result.total_count
                and not result.ssh_fail_count and not result.ping_fail_count):
            errors.append(
                f"仅 {result.ssh_success_count}/{result.total_count} 对 SSH 免密配置成功")
    return not errors, errors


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
    if any(not target.is_local for target in request.targets):
        return _run_remote_no_pass(request)
    args = SimpleNamespace(
        hwpw=request.options.get("hwpw", ""),
        rtpw=request.options.get("rtpw", ""),
        showpw=bool(request.options.get("showpw", False)),
        jobs=request.options.get("jobs", 8),
    )
    output = io.StringIO()
    try:
        with redirect_stdout(output):
            ok, errors = no_pass_check(args)
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)],
                         data={"output": output.getvalue()})
    return RunResult(feature=request.feature, ok=ok, errors=list(errors),
                     data={"output": output.getvalue()})


def _load_shared_no_pass_credentials(hwpw, rtpw):
    """Load/update the same local config file local mode uses; all targets share it."""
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


class _StreamTee:
    """Write feature output both to the caller's stdout and to the captured buffer."""

    def __init__(self, *streams):
        self._streams = streams

    def write(self, text):
        size = 0
        for stream in self._streams:
            try:
                size = max(size, stream.write(text) or 0)
            except Exception:
                pass
        if "\n" in text:
            self.flush()
        return size

    def flush(self):
        for stream in self._streams:
            try:
                stream.flush()
            except Exception:
                pass


def _run_remote_no_pass(request):
    """Configure CPU-OS-to-NPU-OS passwordless SSH on each remote CPU OS."""
    output = io.StringIO()
    errors = []
    overall_ok = True
    with redirect_stdout(_StreamTee(sys.stdout, output)):
        hwpw = str(request.options.get("hwpw") or "")
        rtpw = str(request.options.get("rtpw") or "")
        config_file, password, root_password = _load_shared_no_pass_credentials(hwpw, rtpw)
        if request.options.get("showpw"):
            ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"{ts} - 密码配置: {config_file}")
            print(f"{ts} - HwPassword: {password}")
            print(f"{ts} - RootPassword: {root_password}")
            return RunResult(feature=request.feature, ok=True,
                             data={"output": output.getvalue()})
        if not password:
            print("错误: 用户名和密码不能为空")
            return RunResult(feature=request.feature, ok=False,
                             data={"output": output.getvalue()},
                             errors=["no_pass: 用户名和密码不能为空"])
        print(f"密码配置: {config_file}")
        for target in request.targets:
            try:
                ok, target_errors = _remote_no_pass_target(
                    request, target, password, root_password)
            except Exception as exc:
                ok, target_errors = False, [f"{target.host}: {exc}"]
                print(f"[FAIL] {target.host}: {exc}")
            overall_ok = overall_ok and ok
            errors.extend(target_errors)
    return RunResult(feature=request.feature, ok=overall_ok,
                     data={"output": output.getvalue()}, errors=errors)


def _sftp_read_text(sftp, path):
    try:
        with sftp.open(path, "rb") as handle:
            return handle.read().decode("utf-8", errors="replace")
    except (IOError, OSError, FileNotFoundError):
        return None


def _sftp_write_text(sftp, path, text, mode=0o600):
    with sftp.open(path, "w") as handle:
        handle.write(text.encode("utf-8"))
    try:
        sftp.chmod(path, mode)
    except Exception:
        pass


def _paramiko_exec(client, command, timeout=30):
    """Run one command over an existing paramiko client and return (rc, stdout, stderr)."""
    try:
        _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        rc = int(stdout.channel.recv_exit_status())
        return rc, out, err
    except Exception as exc:
        return 124, "", str(exc)


def _paramiko_exec_input(client, command, input_text, timeout=30):
    """Run one command with stdin text on an existing paramiko client."""
    try:
        stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        stdin.write(input_text)
        stdin.flush()
        stdin.channel.shutdown_write()
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        rc = int(stdout.channel.recv_exit_status())
        return rc, out, err
    except Exception as exc:
        return 124, "", str(exc)


def _remote_mkdir(client, path):
    rc, _out, err = _paramiko_exec(
        client, "mkdir -p {} && chmod 700 {}".format(shlex.quote(path), shlex.quote(path)), 15)
    if rc != 0:
        raise RuntimeError(f"创建远端目录失败 {path}: {err}")


def _remote_ssh_config_text(text, host_alias, target_ip, source_ip, key_file):
    """Mirror NoPassConfigurator._add_ssh_config_entry for the remote ssh config."""
    lines = text.splitlines(keepends=True)
    new_lines = []
    skip = False
    for line in lines:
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


def _remote_quick_ssh_check(client, host_alias):
    command = shlex.join(["ssh", *SSH_PROBE_OPTIONS, "-o", "ConnectTimeout=5",
                          host_alias, "true"])
    rc, _out, _err = _paramiko_exec(client, command, 8)
    return rc == 0


def _remote_setup_npu_key(cpu_client, host_alias, target_ip, source_ip, username,
                          root_password, pub_key_content, askpass_path):
    """Log in with the CPU OS ssh client (source-bound) and append the public key."""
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
    rc, out, err = _paramiko_exec_input(cpu_client, command, outer, timeout=30)
    if rc == 0:
        print("已写入root公钥并放开root登录")
        return True
    detail = (err or out or "").strip().splitlines()
    print("SSH连接失败: {}".format(detail[-1] if detail else f"rc={rc}"))
    return False

def _remote_no_pass_target(request, target, password, root_password):
    """Equivalent of NoPassConfigurator.run, executed against one remote CPU OS."""
    from sprinkler.connect.base import ResultProcessor
    from sprinkler.connect.ssh.os import SSHOSConnector

    jobs = int(request.options.get("jobs") or 8)

    connector = SSHOSConnector(args=request, result_processor=ResultProcessor())
    client = connector.connect_client(target)
    try:
        sftp = client.open_sftp()
        try:
            home = sftp.normalize(".")
            ssh_dir = posixpath.join(home, ".ssh")
            key_file = posixpath.join(ssh_dir, "id_ed25519_ipv6")
            config_path = posixpath.join(ssh_dir, "config")

            from sprinkler.auto.bandwidth.planning.eid_pairs import collect_target_snapshot
            snapshot = collect_target_snapshot(target, request)
            pairs = {}
            for entry in (snapshot.inventory or {}).get("ranks") or []:
                rank = int(entry.get("rank"))
                candidate = snapshot.host_device_pairs.get(rank)
                if candidate is None:
                    candidate = snapshot.host_device_pairs.get(entry.get("device_id"))
                if candidate and len(candidate) >= 2:
                    pairs[rank] = candidate
            total = len(pairs)
            workers = max(1, min(jobs, total or 1))
            print(f"开始配置: {total} 对")
            print(f"并发数: {workers}")
            if not total:
                print("失败: 没有可配置的 host/device pair")
                return False, [f"{target.host}: no host/device pair"]

            # Match the local configurator: old key/config are regenerated.
            for path in (config_path, key_file, key_file + ".pub"):
                try:
                    sftp.remove(path)
                except (IOError, OSError, FileNotFoundError):
                    pass
            _remote_mkdir(client, ssh_dir)
            rc, _out, err = _paramiko_exec(
                client, shlex.join(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", key_file]), 15)
            if rc != 0:
                print(f"SSH密钥准备失败: {err or rc}")
                return False, [f"{target.host}: ssh-keygen failed: {err or rc}"]
            pub_key = _sftp_read_text(sftp, key_file + ".pub")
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
                    ssh_config_text = _remote_ssh_config_text(
                        ssh_config_text, host_alias, target_ip, source_ip, key_file)
                entries.append({"idx": idx, "host_alias": host_alias,
                                "source_ip": source_ip, "target_ip": target_ip,
                                "valid": valid})
            if ssh_config_text:
                _sftp_write_text(sftp, config_path, ssh_config_text)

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
                    if _remote_quick_ssh_check(client, host_alias):
                        return report({"kind": "ssh_success",
                                       "line": f"{prefix}  已配置"})
                    target_ip = entry["target_ip"]
                    source_ip = entry["source_ip"]
                    if _is_ipv6(target_ip):
                        ping_args = ["ping6", "-c", "3", "-W", "2", "-w", "3", target_ip,
                                     "-I", source_ip]
                    else:
                        ping_args = ["ping", "-c", "3", "-W", "2", "-w", "3", target_ip]
                    rc, _out, _err = _paramiko_exec(client, shlex.join(ping_args), 5)
                    if rc != 0:
                        return report({"kind": "ping_fail", "host": host_alias,
                                       "pair": f"{source_ip}->{target_ip}",
                                       "line": f"{prefix}  失败(Ping不通)"})
                    if _remote_setup_npu_key(client, host_alias, target_ip, source_ip,
                                             SSH_LOGIN_USER, root_password, pub_key,
                                             askpass_path):
                        return report({"kind": "ssh_success", "line": f"{prefix}  成功"})
                    return report({"kind": "ssh_fail", "host": host_alias,
                                   "line": f"{prefix}  失败(SSH配置)"})
                except Exception as exc:
                    return report({"kind": "ssh_fail", "host": host_alias,
                                   "line": f"{prefix}  失败(处理异常: {exc})"})

            askpass_path = f"/tmp/sprinkler_nopass_askpass_{os.getpid()}.sh"
            askpass_script = "#!/bin/sh\nprintf '%s\\n' {}\n".format(shlex.quote(password))
            try:
                rc, _out, err = _paramiko_exec(
                    client, "umask 077; : > {}".format(shlex.quote(askpass_path)), 15)
                if rc != 0:
                    raise RuntimeError(f"创建 askpass 文件失败: {err or rc}")
                _sftp_write_text(sftp, askpass_path, askpass_script, mode=0o700)
                results = run_parallel(entries, process_pair, workers=workers,
                                       label="no-pass")
            finally:
                try:
                    sftp.remove(askpass_path)
                except Exception:
                    pass
            ssh_success = sum(1 for item in results if item["kind"] == "ssh_success")
            ssh_fail = sum(1 for item in results if item["kind"] == "ssh_fail")
            ping_fail = sum(1 for item in results if item["kind"] == "ping_fail")
            fail_hosts = [item["host"] for item in results if item["kind"] == "ssh_fail"]
            ping_fail_pairs = [item["pair"] for item in results
                               if item["kind"] == "ping_fail"]
            print(f"汇总: 总{total} SSH成功{ssh_success} SSH失败{ssh_fail} Ping失败{ping_fail}")
            if fail_hosts:
                print("SSH失败: " + ", ".join(fail_hosts))
            if ping_fail_pairs:
                print("Ping失败: " + ", ".join(ping_fail_pairs))
            return (ssh_fail == 0 and ping_fail == 0), [
                f"{target.host}: {item} failed" for item in fail_hosts + ping_fail_pairs
            ]
        finally:
            sftp.close()
    finally:
        client.close()

def no_pass_request_execute(args):
    try:
        request = _request_from_args(args)
    except Exception as exc:
        print(f"error: {exc}")
        return 1
    result = run_feature(request)
    # Remote no_pass streams progress live; only the buffered local output needs replay.
    if result.data and result.data.get("output") and all(t.is_local for t in request.targets):
        print(result.data["output"], end="")
    for error in result.errors:
        print(f"error: {error}")
    return 0 if result.ok else 1
