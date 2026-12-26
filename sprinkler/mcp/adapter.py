"""MCP-facing argument adapter built on the shared RunRequest/RunResult contract."""

from __future__ import annotations

import copy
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
from sprinkler.mcp.schemas import FEATURE_DESCRIPTIONS, OPTION_SCHEMAS
from sprinkler.utils.password_prompt import noninteractive

_TOP_LEVEL_FIELDS = {"targets", "options", "parallel", "timeout", "connect_timeout"}
_TARGET_FIELDS = {"name", "host", "port", "user", "password", "kind"}


def _validate_option(name, value):
    """Validate one option against the schema advertised by tools/list."""
    schema = OPTION_SCHEMAS.get(name, {})
    choices = schema.get("oneOf")
    if choices:
        errors = []
        for choice in choices:
            try:
                _validate_value(value, choice)
                return
            except ValueError as exc:
                errors.append(str(exc))
        raise ValueError(f"options.{name}: " + "; ".join(errors))
    _validate_value(value, schema, f"options.{name}")


def _validate_value(value, schema, path="options"):
    expected = schema.get("type")
    if expected:
        python_type = {"string": str, "integer": int, "number": (int, float),
                       "boolean": bool, "array": list}[expected]
        valid = isinstance(value, python_type)
        # bool is an int in Python, but not JSON Schema integer.
        if expected in {"integer", "number"} and isinstance(value, bool):
            valid = False
        if not valid:
            raise ValueError(f"{path} must be {expected}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} must be one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{path} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{path} must be <= {schema['maximum']}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            _validate_value(item, schema["items"], f"{path}[{index}]")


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
    if "link_mode" in options and "link_mode" not in spec.option_names:
        raise ValueError("options.link_mode 已移除并统一为 options.udie："
                         "0 对应 U0，1 对应 U1，省略表示 U0、U1 都测")
    unknown_options = sorted(set(options) - set(spec.option_names))
    if unknown_options:
        raise ValueError(f"unknown options: {', '.join(unknown_options)}")
    for name, value in options.items():
        _validate_option(name, value)
    return RunRequest(
        feature=feature,
        targets=_targets_from_arguments(spec, arguments.get("targets")),
        options=dict(options),
        parallel=arguments.get("parallel", 8),
        timeout=arguments.get("timeout", spec.default_timeout),
        connect_timeout=arguments.get("connect_timeout", 4),
        connection_type=spec.connection_type,
    )


def call_feature_tool(feature: str, arguments: Any = None) -> dict:
    """Return a JSON-serializable RunResult for an MCP tools/call request."""
    try:
        request = request_from_tool_arguments(feature, arguments)
        with noninteractive():
            return run_feature(request).to_dict()
    except Exception as exc:
        return RunResult(feature=str(feature), ok=False, errors=[str(exc)]).to_dict()


def tool_definitions(features=None) -> list[dict]:
    """Minimal MCP tools/list entries generated from the feature registry."""
    allowed = None if features is None else set(features)
    definitions = []
    for spec in list_features():
        if allowed is not None and spec.name not in allowed:
            continue
        option_names = list(spec.option_names)
        local_hint = (
            "省略 targets 或传 [] 表示本地执行。" if spec.supports_local
            else "此工具仅支持远端 targets，不能省略。"
        )
        definitions.append({
            "name": spec.name,
            "description": FEATURE_DESCRIPTIONS.get(
                spec.name, f"Run sprinkler feature {spec.name} locally or on remote hosts."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "targets": {
                        "type": "array",
                        "description": f"执行目标。{local_hint} 每个 target 的字段见 items。",
                        "items": {
                            "type": "object",
                            "properties": {
                                "host": {"type": "string", "description": "主机名或 IP。"},
                                "port": {"type": "integer", "minimum": 1, "maximum": 65535,
                                         "description": "SSH/Telnet 端口，默认 22。"},
                                "user": {"type": "string", "description": "登录用户名，默认 root。"},
                                "password": {"type": "string",
                                             "description": "登录密码；可省略以使用 SSH key/agent。"},
                                "name": {"type": "string", "description": "显示名称，默认等于 host。"},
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
                        "properties": {
                            name: copy.deepcopy(OPTION_SCHEMAS.get(name, {}))
                            for name in option_names
                        },
                        "additionalProperties": False,
                    },
                    "parallel": {"type": "integer", "minimum": 1, "default": 8,
                                 "description": "并发 worker 数，默认 8。"},
                    "timeout": {"type": "integer", "minimum": 1,
                                "default": spec.default_timeout,
                                "description": f"命令/请求超时秒数，默认 {spec.default_timeout}。"},
                    "connect_timeout": {"type": "integer", "minimum": 1, "default": 4,
                                        "description": "连接超时秒数，默认 4。"},
                },
                "additionalProperties": False,
            },
        })
    return definitions
