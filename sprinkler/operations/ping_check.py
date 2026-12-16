"""Headless ping-check operation.

The operation takes an explicit remote target selector and an explicit server
selector. It never falls back to running on the control host.
"""

from collections.abc import Mapping

from sprinkler.arguments import get_args_parser
from sprinkler.auto.bandwidth.common import mode_list
from sprinkler.auto.bandwidth.planning.ping_check import PingCheckRunner, plan_ping_pairs
from sprinkler.utils.password_prompt import noninteractive

_TARGET_KEYS = frozenset({"ip", "node", "sp", "ca", "xlsx", "user", "pwd"})
_TARGET_SELECTOR_KEYS = _TARGET_KEYS - {"user", "pwd"}


def run_ping_check(target, mode, *, server="0", rank="0-7", link_mode="all", xboard_pair=""):
    """Run ping checks and return a JSON-serializable result.

    ``target`` is a mapping with one of the CLI target selectors (``ip``,
    ``node``, ``sp``, ``ca``, ``xlsx``) plus optional credentials. For ``ip``
    and IP-format ``node`` targets ``server`` is a target index/range; for
    structured targets it is the server-side node selector. Both ends of every
    ping are therefore explicit remote targets. Only xboard modes are
    supported for now. ``rank`` keeps the existing ping-check meaning: it
    selects server-side ranks for xboard modes.
    """
    if not isinstance(target, Mapping):
        raise ValueError("target must be a mapping")
    unknown = set(target) - _TARGET_KEYS
    if unknown:
        raise ValueError(f"unsupported target keys: {','.join(sorted(unknown))}")
    if not any(str(target.get(key) or "").strip() for key in _TARGET_SELECTOR_KEYS):
        raise ValueError("target requires one of ip/node/sp/ca/xlsx")

    mode_text = str(mode or "").strip()
    if not mode_text:
        raise ValueError("mode is required")
    modes = mode_list(mode_text)
    if modes == ["d2d"] and not str(xboard_pair or "").strip():
        raise ValueError("d2d ping-check requires xboard_pair")
    if modes not in (["xd2d"], ["ubg"], ["d2d"]):
        raise ValueError("ping-check only supports xd2d, ubg, or d2d with xboard_pair")

    server_text = str(server or "").strip()
    if not server_text:
        raise ValueError("server selector is required")

    args = get_args_parser().parse_args([])
    for key, value in target.items():
        setattr(args, key, "" if value is None else str(value))
    args.mode = mode_text
    args.rank = str(rank or "")
    args.link_mode = str(link_mode or "all")
    args.xboard_pair_spec = str(xboard_pair or "")
    args.local = server_text
    args.ping_check = True

    with noninteractive():
        ranks, skipped, pairs = plan_ping_pairs(args, None)
        results = PingCheckRunner(args=args, run_log=None).run(pairs)

    passed = sum(1 for result in results if result.get("ok"))
    total = len(results)
    return {
        "operation": "ping_check",
        "ok": total > 0 and passed == total,
        "summary": {
            "mode": mode_text,
            "ranks": ranks,
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "skipped_no_topo_mapping": skipped,
        },
        "results": results,
    }
