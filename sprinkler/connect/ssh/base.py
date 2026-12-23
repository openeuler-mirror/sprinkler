"""SSH connection base connector using paramiko."""
import asyncio
import codecs
import logging
import os
import socket
import subprocess
import time
from pathlib import Path

from sprinkler.connect.base import BaseConnector, _strip_ansi
from sprinkler.connect.targets import ConnectionTarget

logging.getLogger("paramiko.transport").setLevel(logging.CRITICAL)


class _ChannelReader:
    def __init__(self, channel):
        self._channel = channel

    async def read(self, size=4096):
        while True:
            if self._channel.recv_ready():
                data = self._channel.recv(size)
                return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
            await asyncio.sleep(0.1)


class _ChannelWriter:
    def __init__(self, channel):
        self._channel = channel

    async def drain(self):
        pass

    def write(self, data):
        self._channel.send(data)

    def close(self):
        self._channel.close()

    async def wait_closed(self):
        pass


class SSHConnector(BaseConnector):
    def _run_commands(self, target: ConnectionTarget, commands: list[str], on_result=None):
        raise NotImplementedError("Subclasses must implement _run_commands")

    def _establish_connection(self, target: ConnectionTarget):
        target = ConnectionTarget.from_value(target)
        target_error = target.validate()
        if target_error:
            raise ValueError(target_error)

        try:
            import paramiko
        except Exception as exc:
            raise RuntimeError(f"dependency: paramiko unavailable: {exc}") from exc

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        label = self.target_label(target)
        self.log_info(f'正在尝试连接到 {label}')

        try:
            try:
                self._connect_paramiko(client, target, paramiko)
            except Exception as exc:
                if target.password or self._classify_paramiko_connect_error(exc, paramiko) != "auth":
                    raise
                password = self._collect_passwords(target)[0]
                if not password:
                    raise
                client.close()
                client = paramiko.SSHClient()
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                self.log_info(f'{label} 认证失败，使用交互输入的密码重试')
                self._connect_paramiko(client, target, paramiko, password=password)
        except Exception as exc:
            client.close()
            error_type = self._classify_paramiko_connect_error(exc, paramiko)
            raise RuntimeError(f"{error_type}: {exc}") from exc

        self.log_info(f'成功连接到 {label}')
        return client

    def _connect_paramiko(self, client, target: ConnectionTarget, paramiko,
                          password=None, key_filename=None, sock=None):
        config = self._ssh_config(target.host, paramiko)
        identity_files = self._identity_files(config.get("identityfile"))
        password = target.password if password is None else password
        has_password = bool(password)
        kwargs = {
            "hostname": config.get("hostname") or target.host,
            "port": int(config.get("port") or target.port),
            "username": target.user,
            "password": password or None,
            "timeout": self.connect_timeout,
            "banner_timeout": self.connect_timeout,
            "auth_timeout": self.connect_timeout,
            "allow_agent": not has_password,
            "look_for_keys": not has_password,
        }
        if key_filename:
            kwargs["key_filename"] = [os.path.expanduser(str(key_filename))]
            kwargs["allow_agent"] = False
            kwargs["look_for_keys"] = False
        elif identity_files:
            kwargs["key_filename"] = identity_files
        proxycommand = str(config.get("proxycommand") or "").strip()
        if sock is not None:
            kwargs["sock"] = sock
        elif proxycommand and proxycommand.lower() != "none":
            kwargs["sock"] = paramiko.ProxyCommand(proxycommand)
        client.connect(**kwargs)

    def _ssh_config(self, host, paramiko):
        cache = getattr(self, "_ssh_config_cache", {})
        if host in cache:
            return cache[host]

        config = self._openssh_effective_config(host) or self._paramiko_ssh_config(host, paramiko)
        cache[host] = config
        self._ssh_config_cache = cache
        return config

    def _openssh_effective_config(self, host):
        try:
            output = subprocess.run(
                ["ssh", "-G", str(host or "")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
            ).stdout
        except Exception:
            return {}
        config = {}
        for line in output.splitlines():
            key, _, value = line.partition(" ")
            key = key.strip().lower()
            value = value.strip()
            if key == "identityfile":
                config.setdefault(key, []).append(value)
            elif key in {"hostname", "port", "user", "proxycommand"}:
                config[key] = value
        return config

    def _paramiko_ssh_config(self, host, paramiko):
        path = Path.home() / ".ssh" / "config"
        if not path.exists():
            return {}
        try:
            config = paramiko.SSHConfig()
            with path.open("r", encoding="utf-8", errors="replace") as fp:
                config.parse(fp)
            return config.lookup(str(host or ""))
        except Exception:
            return {}

    def _identity_files(self, values):
        if not values:
            return []
        items = values if isinstance(values, (list, tuple)) else [values]
        paths = []
        for item in items:
            path = os.path.expanduser(str(item or "").strip().strip("'\""))
            if path and path.lower() != "none" and Path(path).exists():
                paths.append(path)
        return paths

    def _run_ssh_command(self, client, target: ConnectionTarget, cmd: str):
        return self._run_paramiko_command(client, target, cmd)

    def _run_command_stream(self, target: ConnectionTarget, cmd: str, on_stdout):
        """Run one command on a dedicated connection, feeding stdout chunks."""
        client = self._establish_connection(target)
        try:
            return self._run_paramiko_command(client, target, cmd, on_stdout=on_stdout)
        finally:
            client.close()

    def _run_paramiko_command(self, client, target: ConnectionTarget, cmd: str,
                              on_stdout=None, timeout: int = None, tty: bool = False):
        start = time.time()
        timeout = self.command_timeout if timeout is None else int(timeout)
        try:
            _stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout, get_pty=bool(tty))
            channel = stdout.channel
            channel.settimeout(timeout)
            if on_stdout is None:
                out = self._decode_text(stdout.read())
                err = self._decode_text(stderr.read())
                rc = int(channel.recv_exit_status())
            else:
                out, err, rc = self._read_stream(channel, on_stdout)
            return self.result_processor.make(
                target, cmd, rc == 0, rc, "" if rc == 0 else "command", out, err, time.time() - start, self.backend_name()
            )
        except (socket.timeout, TimeoutError) as exc:
            return self.result_processor.make(
                target, cmd, False, 255, "timeout", "", str(exc), time.time() - start, self.backend_name()
            )
        except Exception as exc:
            return self.result_processor.make(
                target, cmd, False, 255, "command", "", str(exc), time.time() - start, self.backend_name()
            )

    def _read_stream(self, channel, on_stdout):
        """Read a paramiko channel until exit, forwarding stdout chunks."""
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        out_parts = []
        err_parts = []
        last_data = time.time()
        while True:
            progressed = False
            if channel.recv_ready():
                data = channel.recv(65536)
                if data:
                    progressed = True
                    text = decoder.decode(data)
                    if text:
                        out_parts.append(text)
                        on_stdout(text)
            if channel.recv_stderr_ready():
                data = channel.recv_stderr(65536)
                if data:
                    progressed = True
                    err_parts.append(self._decode_text(data))
            if progressed:
                last_data = time.time()
                continue
            if channel.exit_status_ready():
                break
            if time.time() - last_data > self.command_timeout:
                raise socket.timeout(
                    f"command timed out after {self.command_timeout}s")
            time.sleep(0.05)
        while channel.recv_ready():
            text = decoder.decode(channel.recv(65536))
            if text:
                out_parts.append(text)
                on_stdout(text)
        while channel.recv_stderr_ready():
            data = channel.recv_stderr(65536)
            if not data:
                break
            err_parts.append(self._decode_text(data))
        tail = decoder.decode(b"", final=True)
        if tail:
            out_parts.append(tail)
            on_stdout(tail)
        rc = int(channel.recv_exit_status())
        return "".join(out_parts), "".join(err_parts), rc

    def _classify_paramiko_connect_error(self, exc: Exception, paramiko):
        import socket as _socket

        if isinstance(exc, (_socket.timeout, TimeoutError)):
            return "timeout"
        if isinstance(exc, (paramiko.AuthenticationException, paramiko.BadAuthenticationType)):
            return "auth"
        if isinstance(exc, paramiko.SSHException):
            text = str(exc).casefold()
            if self._looks_like_backend_error(text):
                return "backend"
            if "timed out" in text or "timeout" in text:
                return "timeout"
            if "authentication" in text or "auth" in text or "password" in text:
                return "auth"
            return "network"
        if isinstance(exc, (paramiko.ssh_exception.NoValidConnectionsError, ConnectionRefusedError, OSError, _socket.gaierror)):
            text = str(exc).casefold()
            if "timed out" in text or "timeout" in text:
                return "timeout"
            return "network"
        return "unknown"

    def connect_client(self, target: ConnectionTarget):
        return self._establish_connection(target)

    def _collect_passwords(self, target):
        pwd = getattr(target, 'password', None) if hasattr(target, 'password') else None
        if pwd:
            return [pwd]
        kind = str((getattr(target, "meta", None) or {}).get("kind") or "")
        if kind.endswith("_os"):
            category, label = "os", "OS"
        elif kind in {"switch", "5808_front"}:
            category, label = "huawei", "交换机"
        else:
            category, label = "bmc", "BMC"
        from sprinkler.utils.password_prompt import prompt_password
        return [prompt_password(category, label)]

    def _connect_with_passwords(self, target: ConnectionTarget, error_classifier=None):
        import paramiko

        if error_classifier is None:
            error_classifier = lambda exc: self._classify_paramiko_connect_error(exc, paramiko)

        passwords_to_try = self._collect_passwords(target)
        client = None
        last_error = None

        for pwd in passwords_to_try or [""]:
            try:
                self.log_info(f'正在尝试连接到 {self.target_label(target)}')
                client = paramiko.SSHClient()
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                client.connect(
                    hostname=target.host,
                    port=target.port,
                    username=target.user,
                    password=pwd,
                    timeout=self.connect_timeout,
                    banner_timeout=self.connect_timeout,
                    auth_timeout=self.connect_timeout,
                    allow_agent=False,
                    look_for_keys=False,
                )
                return client, None
            except Exception as exc:
                last_error = exc
                if client:
                    client.close()
                client = None
                continue

        return None, last_error
