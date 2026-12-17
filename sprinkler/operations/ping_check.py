"""Headless remote ping-check operation."""

from collections.abc import Mapping

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.planning.remote_ping_check import run_remote_ping_check
from sprinkler.utils.password_prompt import noninteractive

_TARGET_KEYS = frozenset({"ip", "node", "sp", "ca", "xlsx", "user", "pwd"})
_TARGET_SELECTOR_KEYS = _TARGET_KEYS - {"user", "pwd"}


def run_ping_check(target, rank="0-7", mode=None):
    """Run ping checks and return a JSON-serializable result.

    ``target`` is a mapping with one of the CLI target selectors (``ip``,
    ``node``, ``sp``, ``ca``, ``xlsx``) plus optional credentials. Targets are
    checked independently and must be remote CPU OS hosts. ``rank`` selects
    NPU ranks on every target. When ``mode`` is omitted, one rank means
    h2d/d2h and multiple ranks mean h2d/d2h/d2d.
    """
    if not isinstance(target, Mapping):
        raise ValueError("target must be a mapping")
    unknown = set(target) - _TARGET_KEYS
    if unknown:
        raise ValueError(f"unsupported target keys: {','.join(sorted(unknown))}")
    if not any(str(target.get(key) or "").strip() for key in _TARGET_SELECTOR_KEYS):
        raise ValueError("target requires one of ip/node/sp/ca/xlsx")

    args = get_args_parser().parse_args([])
    for key, value in target.items():
        setattr(args, key, "" if value is None else str(value))
    args.rank = str(rank or "")
    args.ping_check = True

    with noninteractive():
        outcome = run_remote_ping_check(args, mode=mode)

    results = outcome["results"]
    passed = sum(1 for result in results if result.get("ok"))
    total = len(results)
    return {
        "operation": "ping_check",
        "ok": total > 0 and passed == total,
        "summary": {
            "modes": outcome["modes"],
            "ranks": outcome["ranks"],
            "targets": len(outcome["targets"]),
            "total": total,
            "passed": passed,
            "failed": total - passed,
        },
        "results": results,
    }
