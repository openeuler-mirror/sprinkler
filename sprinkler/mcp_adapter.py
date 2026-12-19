"""MCP-facing argument adapter built on the shared RunRequest/RunResult contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sprinkler.connect.targets import ConnectionTarget, local_target
from sprinkler.execution import (
    FeatureSpec,
    RunRequest,
    RunResult,
    get_feature,
    list_features,
    run_feature,
)

_TOP_LEVEL_FIELDS = {"targets", "options", "parallel", "timeout", "connect_timeout"}
_TARGET_FIELDS = {"name", "host", "port", "user", "password", "kind"}


def _targets_from_arguments(spec: FeatureSpec, values: Any) -> tuple[ConnectionTarget, ...]:
    if values is None or values == []:
        if not spec.supports_local:
            raise ValueError(f"{spec.name} does not support local execution")
        if not spec.target_type:
            raise ValueError(f"{spec.name} has no local target type")
        return (local_target(spec.target_type),)
    if not isinstance(values, list):
        raise ValueError("targets must be an array")

    targets = []
    for index, value in enumerate(values):
        if not isinstance(value, Mapping):
            raise ValueError(f"targets[{index}] must be an object")
        unknown = sorted(set(value) - _TARGET_FIELDS)
        if unknown:
            raise ValueError(f"targets[{index}] has unknown fields: {', '.join(unknown)}")
        host = str(value.get("host") or "").strip()
        if not host:
            raise ValueError(f"targets[{index}].host is required")
        target = ConnectionTarget(
            name=str(value.get("name") or host),
            host=host,
            port=value.get("port", 22),
            user=str(value.get("user") or "root"),
            password=str(value.get("password") or ""),
            meta={"kind": str(value.get("kind") or spec.target_type),
                  "node": index, "source": "mcp"},
        )
        error = target.validate()
        if error:
            raise ValueError(f"targets[{index}]: {error}")
        targets.append(target)
    return tuple(targets)


def request_from_tool_arguments(feature: str, arguments: Any) -> RunRequest:
    spec = get_feature(feature)
    if spec is None:
        raise ValueError(f"unknown feature: {feature}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise ValueError("arguments must be an object")
    unknown = sorted(set(arguments) - _TOP_LEVEL_FIELDS)
    if unknown:
        raise ValueError(f"unknown arguments: {', '.join(unknown)}")
    options = arguments.get("options") or {}
    if not isinstance(options, Mapping):
        raise ValueError("options must be an object")
    unknown_options = sorted(set(options) - set(spec.option_names))
    if unknown_options:
        raise ValueError(f"unknown options: {', '.join(unknown_options)}")
    return RunRequest(
        feature=feature,
        targets=_targets_from_arguments(spec, arguments.get("targets")),
        options=dict(options),
        parallel=arguments.get("parallel", 8),
        timeout=arguments.get("timeout", 60),
        connect_timeout=arguments.get("connect_timeout", 4),
        connection_type=spec.connection_type,
    )


def call_feature_tool(feature: str, arguments: Any = None) -> dict:
    """Return a JSON-serializable RunResult for an MCP tools/call request."""
    try:
        request = request_from_tool_arguments(feature, arguments)
        return run_feature(request).to_dict()
    except Exception as exc:
        return RunResult(feature=str(feature), ok=False, errors=[str(exc)]).to_dict()


def tool_definitions() -> list[dict]:
    """Minimal MCP tools/list entries generated from the feature registry."""
    definitions = []
    for spec in list_features():
        option_names = list(spec.option_names)
        definitions.append({
            "name": spec.name,
            "description": f"Run sprinkler feature {spec.name} locally or on remote hosts.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "targets": {
                        "type": "array",
                        "description": "Remote targets; omit or pass [] to run locally.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "host": {"type": "string"},
                                "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                                "user": {"type": "string"},
                                "password": {"type": "string"},
                                "name": {"type": "string"},
                                "kind": {
                                    "type": "string",
                                    "description": "目标类型（如 cpu_os、cpu_bmc、npu_bmc、roce_bmc）；缺省用工具默认类型",
                                },
                            },
                            "required": ["host"],
                            "additionalProperties": False,
                        },
                    },
                    "options": {
                        "type": "object",
                        "properties": {name: {} for name in option_names},
                        "additionalProperties": False,
                    },
                    "parallel": {"type": "integer", "minimum": 1, "default": 8},
                    "timeout": {"type": "integer", "minimum": 1, "default": 60},
                    "connect_timeout": {"type": "integer", "minimum": 1, "default": 4},
                },
                "additionalProperties": False,
            },
        })
    return definitions
