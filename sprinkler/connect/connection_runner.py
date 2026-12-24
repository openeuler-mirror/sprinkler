"""Unified runner for various connection types."""

from sprinkler.connect.base import BaseConnector, ResultProcessor
from sprinkler.utils.utils import env_text_b64, positive_int_or_default, read_text_command_file
from sprinkler.connect.ssh.os import SSHOSConnector
from sprinkler.connect.local_os import LocalOSConnector
from sprinkler.connect.ssh.switch import SwitchSSHConnector
from sprinkler.connect.ssh.bmc import SSHBMCConnector
from sprinkler.connect.telnet.bmc import TelnetBMCConnector
from sprinkler.connect.telnet.com import TelnetCOMConnector
from sprinkler.connect.ssh.sol.npu import NPU1213Connector
from sprinkler.connect.ssh.sol.cpu import CPU1213Connector
from sprinkler.connect.ssh.npu_os import NPUOSConnector
from sprinkler.connect.sftp.base import SFTPConnector
from sprinkler.connect.sftp.meswitch import SFTPMeSwitchConnector
from sprinkler.connect.sftp.bmc import SFTPBMCConnector
from sprinkler.connect.targets import ConnectionTarget
from sprinkler.concurrency import run_parallel

CONNECTION_TYPE_BY_KIND = {
    "cpu_os": "ssh_os",
    "cpu_bmc": "ssh_bmc",
    "cpu_1213": "cpu_1213",
    "npu_bmc": "ssh_bmc",
    "npu_1213": "npu_1213",
    "sfu_bmc": "ssh_bmc",
    "sfu_com": "telnet_com",
    "roce_bmc": "ssh_bmc",
    "roce_com": "telnet_com",
    "smn_os": "ssh_os",
    "smn_bmc": "ssh_os",
    "5808_front": "ssh_switch",
    "npu_os": "npu_os",
}

CONNECTOR_MAP = {
    "ssh_os": SSHOSConnector,
    "local_os": LocalOSConnector,
    "ssh_switch": SwitchSSHConnector,
    "ssh_bmc": SSHBMCConnector,
    "telnet_bmc": TelnetBMCConnector,
    "telnet_com": TelnetCOMConnector,
    "npu_1213": NPU1213Connector,
    "cpu_1213": CPU1213Connector,
    "npu_os": NPUOSConnector,
    "sftp": SFTPConnector,
    "sftp_meswitch": SFTPMeSwitchConnector,
    "sftp_bmc": SFTPBMCConnector,
}


def normalize_commands(args=None, commands=None):
    if commands is None:
        commands = list(getattr(args, "cmd", []) or [])
        remote_text = env_text_b64("SPRINKLER_REMOTE_COMMANDS_B64")
        if remote_text:
            commands.extend(remote_text.splitlines())
        file_path = getattr(args, "file", None)
        if file_path:
            commands.extend(read_text_command_file(file_path).splitlines())

    if isinstance(commands, str):
        command_list = [commands.strip()]
    else:
        command_list = []
        for raw in commands:
            cmd = str(raw or "").strip()
            if cmd and not cmd.startswith("#"):
                command_list.append(cmd)

    if not command_list:
        raise ValueError("commands cannot be empty")
    return command_list

class ConnectionRunner:
    DEFAULT_PARALLEL = 8

    def __init__(self, args=None, run_log=None, connector: BaseConnector = None, parallel: int = None,
                 connector_factory=None):
        self.args = args
        self.run_log = run_log
        if connector is None and connector_factory is None:
            connector = SSHOSConnector(args=args, result_processor=ResultProcessor(), run_log=run_log)
        self.connector = connector
        self.connector_factory = connector_factory
        self._parallel = parallel

    def _connector_for(self, target):
        if self.connector_factory is None:
            return self.connector
        return self.connector_factory(target)

    def run(self, targets, commands=None, on_result=None, deferred_provider=None):
        target_list = self._normalize_targets(targets)
        if not target_list:
            raise ValueError("targets cannot be empty")
        command_lists = self._normalize_command_lists(commands, len(target_list))

        batches = self._run_jobs(
            list(zip(target_list, command_lists)),
            on_result=on_result, deferred_provider=deferred_provider)
        return [result for batch in batches for result in batch]

    def _normalize_command_lists(self, commands, target_count):
        if commands is None or isinstance(commands, str):
            command_list = self._normalize_commands(commands)
            return [command_list for _ in range(target_count)]
        values = list(commands)
        if values and all(isinstance(item, (list, tuple)) for item in values):
            if len(values) != target_count:
                raise ValueError("per-target commands count must match targets")
            return [self._normalize_commands(item) for item in values]
        if any(isinstance(item, (list, tuple)) for item in values):
            raise ValueError("commands must be all strings or one command list per target")
        command_list = self._normalize_commands(values)
        return [command_list for _ in range(target_count)]

    def _run_jobs(self, jobs, on_result=None, deferred_provider=None):
        max_workers = self._resolve_parallel(len(jobs))
        batches = run_parallel(
            jobs,
            lambda job: self._connector_for(job[0]).run_target(
                job[0], job[1], on_result=on_result, deferred_provider=deferred_provider
            ),
            workers=max_workers,
            label="targets",
        )

        for (target, _commands), batch in zip(jobs, batches):
            if self.run_log is not None:
                self.run_log.write_target_results(BaseConnector.target_label(target), batch)
        return batches

    def _resolve_parallel(self, target_count: int) -> int:
        if self._parallel is not None:
            return min(self._parallel, target_count)
        return min(positive_int_or_default(getattr(self.args, "parallel", self.DEFAULT_PARALLEL), self.DEFAULT_PARALLEL, "-parallel"), target_count)

    def _normalize_commands(self, commands):
        return normalize_commands(self.args, commands)
    def _normalize_targets(self, targets):
        if isinstance(targets, (ConnectionTarget, dict, str)):
            target_values = [targets]
        else:
            try:
                target_values = list(targets or [])
            except TypeError:
                target_values = [targets]
        return [ConnectionTarget.from_value(target) for target in target_values]


def create_runner(args=None, run_log=None, connection_type: str = "ssh_os",
                  connector_factory=None):
    if connector_factory is not None:
        return ConnectionRunner(args=args, run_log=run_log,
                                connector_factory=connector_factory)
    connector = make_connector(connection_type, args=args, run_log=run_log)
    return ConnectionRunner(args=args, run_log=run_log, connector=connector)


def make_connector(connection_type, args=None, run_log=None):
    connector_class = CONNECTOR_MAP.get(connection_type)
    if connector_class is None:
        raise ValueError(f"unknown connection type: {connection_type}")
    return connector_class(args=args, result_processor=ResultProcessor(), run_log=run_log)
