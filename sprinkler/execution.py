"""Request/result contract shared by the CLI and MCP input layers."""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Mapping

from sprinkler.connect.connection_runner import create_runner
from sprinkler.connect.targets import ConnectionTarget


@dataclass(frozen=True)
class RunRequest:
    feature: str
    targets: tuple[ConnectionTarget, ...]
    options: Mapping[str, Any] = field(default_factory=dict)
    parallel: int = 8
    timeout: int = 60
    connect_timeout: int = 4
    connection_type: str = "ssh_os"

    def __post_init__(self):
        feature = str(self.feature or "").strip()
        if not feature:
            raise ValueError("feature is required")
        object.__setattr__(self, "feature", feature)
        object.__setattr__(
            self, "targets", tuple(ConnectionTarget.from_value(target) for target in self.targets))
        if not self.targets:
            raise ValueError("targets cannot be empty")
        object.__setattr__(self, "options", dict(self.options or {}))
        for name in ("parallel", "timeout", "connect_timeout"):
            try:
                value = int(getattr(self, name))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} must be positive") from exc
            if value <= 0:
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, value)
        object.__setattr__(
            self, "connection_type", str(self.connection_type or "ssh_os"))


@dataclass
class RunResult:
    feature: str
    ok: bool
    data: dict = field(default_factory=dict)
    targets: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    log_dir: str | None = None

    def to_dict(self) -> dict:
        return {
            "feature": self.feature,
            "ok": self.ok,
            "data": self.data,
            "targets": self.targets,
            "errors": self.errors,
            "log_dir": self.log_dir,
        }


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    handler: Callable[["RunRequest", Any], RunResult]
    target_type: str = ""
    supports_local: bool = True
    option_names: tuple[str, ...] = ()
    connection_type: str = "ssh_os"


_FEATURES: dict[str, FeatureSpec] = {}
_FEATURE_MODULES = {
    "cpu_perf_query": "sprinkler.auto.base.cpu_perf_query",
    "check_board_id": "sprinkler.auto.base.check_board_id",
    "flops": "sprinkler.auto.health.flops",
    "npu_resource_check": "sprinkler.auto.health.npu_resource_check",
    "npu_resource_kill": "sprinkler.auto.health.npu_resource_kill",
    "device_online": "sprinkler.auto.health.device_online",
    "cluster_eth": "sprinkler.auto.base.cluster_eth",
    "config_hugepage": "sprinkler.auto.health.config_hugepage",
    "stop_firewall": "sprinkler.auto.health.stop_firewall",
    "cpu_os_connect": "sprinkler.connect.connect",
    "cpu_bmc_connect": "sprinkler.connect.connect",
    "cpu_1213_connect": "sprinkler.connect.connect",
    "npu_bmc_connect": "sprinkler.connect.connect",
    "npu_1213_connect": "sprinkler.connect.connect",
    "sfu_bmc_connect": "sprinkler.connect.connect",
    "sfu_com_connect": "sprinkler.connect.connect",
    "roce_bmc_connect": "sprinkler.connect.connect",
    "roce_com_connect": "sprinkler.connect.connect",
    "smn_os_connect": "sprinkler.connect.connect",
    "smn_bmc_connect": "sprinkler.connect.connect",
    "5808_front_connect": "sprinkler.connect.connect",
    "npu_os_connect": "sprinkler.connect.connect",
    "cpu_1213_smn_connect": "sprinkler.connect.smn",
    "npu_1213_smn_connect": "sprinkler.connect.smn",
    "sfu_com_smn_connect": "sprinkler.connect.smn",
    "cpu_bmc_smn_connect": "sprinkler.connect.smn",
    "npu_bmc_smn_connect": "sprinkler.connect.smn",
    "sfu_bmc_smn_connect": "sprinkler.connect.smn",
    "check_version": "sprinkler.auto.runtime.check.check_version",
    "ssh_check": "sprinkler.auto.runtime.general.ssh_check",
    "ping_check": "sprinkler.auto.bandwidth.planning.remote_ping_check",
    "npu_ip": "sprinkler.auto.bandwidth.planning.eid_pairs",
    "pairs": "sprinkler.auto.bandwidth.planning.eid_pairs",
    "execute_npu": "sprinkler.network.execute_npu",
    "pn_check": "sprinkler.checker.serdes.pn",
    "cluster_nopass": "sprinkler.auto.base.cluster_nopass",
    "no_pass": "sprinkler.auto.base.no_pass",
    "urma_bandwidth": "sprinkler.auto.bandwidth.core.runner",
    "urma_cmd": "sprinkler.auto.bandwidth.core.command_preview",
}


def register_feature(name: str, *, target_type: str = "", supports_local: bool = True,
                     option_names: tuple[str, ...] = (), connection_type: str = "ssh_os"):
    def decorator(handler):
        _FEATURES[name] = FeatureSpec(
            name=name, handler=handler, target_type=target_type, supports_local=supports_local,
            option_names=tuple(option_names), connection_type=connection_type)
        return handler

    return decorator


def get_feature(name: str) -> FeatureSpec | None:
    spec = _FEATURES.get(name)
    if spec is not None:
        return spec
    module_name = _FEATURE_MODULES.get(name)
    if module_name:
        importlib.import_module(module_name)
        spec = _FEATURES.get(name)
    return spec


def list_features() -> list[FeatureSpec]:
    for name in _FEATURE_MODULES:
        get_feature(name)
    return list(_FEATURES.values())


def run_feature(request: RunRequest, run_log=None) -> RunResult:
    try:
        spec = get_feature(request.feature)
        if spec is None:
            return RunResult(feature=request.feature, ok=False, errors=[f"unknown feature: {request.feature}"])
        if not spec.supports_local and all(target.is_local for target in request.targets):
            return RunResult(
                feature=request.feature, ok=False,
                errors=[f"{request.feature} does not support local execution"])
        return spec.handler(request, run_log)
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])


def create_request_runner(request: RunRequest, run_log=None):
    local_flags = [target.is_local for target in request.targets]
    if any(local_flags) and not all(local_flags):
        raise ValueError("local and remote targets cannot be mixed in one request")
    execution_args = SimpleNamespace(
        parallel=request.parallel, timeout=request.timeout,
        connect_timeout=request.connect_timeout,
    )
    return create_runner(
        args=execution_args, run_log=run_log,
        connection_type="local_os" if all(local_flags) else request.connection_type,
    )


def execute_commands(request: RunRequest, commands, on_result=None, run_log=None):
    runner = create_request_runner(request, run_log)
    return runner.run(list(request.targets), list(commands), on_result=on_result)


def execute_command_jobs(request: RunRequest, jobs, on_result=None, run_log=None):
    runner = create_request_runner(request, run_log)
    return runner.run_jobs(jobs, on_result=on_result)
