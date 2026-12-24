"""CLI-facing argument adapter built on the shared RunRequest/RunResult contract."""

from __future__ import annotations

import sys
from typing import Any, Mapping

from sprinkler.connect.targets import TargetContext
from sprinkler.execution import RunRequest, get_feature
from sprinkler.utils.utils import positive_int_or_default


def option_passed(*names) -> bool:
    """True when any alias was explicitly present on the CLI."""
    for arg in sys.argv[1:]:
        for name in names:
            if arg == name or arg.startswith(name + "="):
                return True
    return False


def request_from_args(args, feature: str, *, options: Mapping[str, Any] | None = None,
                      parallel=None, timeout=None, connect_timeout=None) -> RunRequest:
    spec = get_feature(feature)
    if spec is None:
        raise ValueError(f"unknown feature: {feature}")
    if options is not None and set(options) - set(spec.option_names):
        unknown = sorted(set(options) - set(spec.option_names))
        raise ValueError(f"unknown options: {', '.join(unknown)}")

    def value(name, override, default):
        if override is not None:
            return override
        raw = getattr(args, name, None)
        # CLI argparse 给 -timeout 的默认值是 60；功能自己的默认超时应在不传 -timeout 时生效。
        if name == "timeout" and not option_passed("-timeout") and raw == 60:
            raw = default
        return positive_int_or_default(raw, default, f"-{name.replace('_', '-')}")

    targets = TargetContext(args).get_run_targets(
        spec.target_type or "cpu_os", allow_local=spec.supports_local)
    return RunRequest(
        feature=feature,
        targets=tuple(targets),
        options=dict(options or {}),
        parallel=value("parallel", parallel, 8),
        timeout=value("timeout", timeout, spec.default_timeout),
        connect_timeout=value("connect_timeout", connect_timeout, 4),
        connection_type=spec.connection_type,
    )
