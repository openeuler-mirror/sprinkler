"""Small file/command interface shared by local and SSH-managed CPU hosts."""

from __future__ import annotations

import posixpath
import shlex
import subprocess
from contextlib import contextmanager
from pathlib import Path

from sprinkler.connect.base import ResultProcessor


class LocalNodeSession:
    def __init__(self):
        self.home = str(Path.home())

    def run(self, command, timeout=30):
        try:
            done = subprocess.run(command, shell=True, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
            return done.returncode, done.stdout or "", done.stderr or ""
        except subprocess.TimeoutExpired as exc:
            return 124, _text(exc.stdout), _text(exc.stderr) or str(exc)
        except Exception as exc:
            return 125, "", str(exc)

    def run_input(self, command, input_text, timeout=30):
        try:
            done = subprocess.run(command, shell=True, input=input_text,
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
            return done.returncode, done.stdout or "", done.stderr or ""
        except subprocess.TimeoutExpired as exc:
            return 124, _text(exc.stdout), _text(exc.stderr) or str(exc)
        except Exception as exc:
            return 125, "", str(exc)

    def read_text(self, path):
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def write_text(self, path, text, mode=0o600):
        file_path = Path(path)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(text, encoding="utf-8")
        file_path.chmod(mode)

    def remove(self, path):
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass

    def mkdir(self, path):
        Path(path).mkdir(parents=True, exist_ok=True)
        Path(path).chmod(0o700)

    def close(self):
        pass


class RemoteNodeSession:
    def __init__(self, client, sftp, home):
        self.client = client
        self.sftp = sftp
        self.home = home

    def run(self, command, timeout=30):
        return _paramiko_exec(self.client, command, timeout)

    def run_input(self, command, input_text, timeout=30):
        return _paramiko_exec_input(self.client, command, input_text, timeout)

    def read_text(self, path):
        try:
            with self.sftp.open(path, "rb") as handle:
                return handle.read().decode("utf-8", errors="replace")
        except (IOError, OSError):
            return None

    def write_text(self, path, text, mode=0o600):
        with self.sftp.open(path, "w") as handle:
            handle.write(text.encode("utf-8"))
        try:
            self.sftp.chmod(path, mode)
        except Exception:
            pass

    def remove(self, path):
        try:
            self.sftp.remove(path)
        except (IOError, OSError):
            pass

    def mkdir(self, path):
        rc, _out, err = self.run(
            "mkdir -p {} && chmod 700 {}".format(
                _quote(path), _quote(path)), 15)
        if rc != 0:
            raise RuntimeError(f"创建远端目录失败 {path}: {err}")

    def close(self):
        try:
            self.sftp.close()
        finally:
            self.client.close()


@contextmanager
def open_node_session(target, args):
    """Open the same small session API for the local host or an SSH target."""
    if target.is_local:
        session = LocalNodeSession()
    else:
        from sprinkler.connect.ssh.os import SSHOSConnector

        connector = SSHOSConnector(args=args, result_processor=ResultProcessor())
        client = connector.connect_client(target)
        try:
            sftp = client.open_sftp()
            home = sftp.normalize(".")
        except Exception:
            client.close()
            raise
        session = RemoteNodeSession(client, sftp, home)
    try:
        yield session
    finally:
        session.close()


def path_from_home(session, *parts):
    return posixpath.join(session.home, *parts)


def _quote(value):
    return shlex.quote(str(value))


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _paramiko_exec(client, command, timeout=30):
    try:
        _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        rc = int(stdout.channel.recv_exit_status())
        return rc, out, err
    except Exception as exc:
        return 124, "", str(exc)


def _paramiko_exec_input(client, command, input_text, timeout=30):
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
