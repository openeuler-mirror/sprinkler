"""Physical-port EID discovery and pair expansion for per-port bandwidth testing.

This module is the single source of truth for:
  - machine-type → die / port stride / mode config
  - converting ``-udie`` + ``-macros`` to EID 3rd-group hex values
  - extracting physical port entries from urma_admin show output
  - expanding a base pair into N per-physical-port pairs

It does NOT own execution logic; callers in runner.py / command_preview.py
drive the actual traffic or command preview.
"""

import re
import sys

from sprinkler.auto.bandwidth.common.pairs import pair_result
from sprinkler.auto.bandwidth.common.route_conf import RouteConf
from sprinkler.base.ranges import parse_range

# ── machine-type configuration ──────────────────────────────────────────────
#   die_offset    : hex offset per die (0x40); d1 base = 0x40, d2 base = 0x80.
#   port_stride   : multiplier per macro number; A5=1, A6=2.
#   default_macros: suggested macro range for this machine type (shown in error).
#   allowed_modes : bandwidth modes that support physical-port testing.
#
#   Formula: eid_3rd = udie * die_offset + macro * port_stride
#     A5 udie=0 macro=1 → 0*0x40 + 1*1 = 0x0001
#     A5 udie=1 macro=4 → 1*0x40 + 4*1 = 0x0044
#     A6 udie=0 macro=1 → 0*0x40 + 1*2 = 0x0002
#     A6 udie=1 macro=4 → 1*0x40 + 4*2 = 0x0048

MACHINE_CONFIGS = {
    "a5_server": {
        "die_offset": 0x40,
        "port_stride": 1,
        "default_macros": "1-8",
        "allowed_modes": {"xd2d"},
    },
    "a6_server": {
        "die_offset": 0x40,
        "port_stride": 2,
        "default_macros": "0-7",
        "allowed_modes": {"d2d"},
    },
}

#: Default value of ``-macros`` from the prbs argument group.
_PRBS_MACROS_DEFAULT = "0-7"

# ── per-physical-port bandwidth threshold ────────────────────────────────────

def phy_port_bw_threshold(args):
    """Return the BW threshold from ``-target``, or ``None`` to skip checking.

    The ``-target`` arg is shared with prbs (default ``1e-9``).  Values ≤ 0
    are treated as "no threshold".  The numeric value is compared directly
    against the measured mean BW without unit conversion.
    """
    value = float(getattr(args, "target", 0) or 0)
    return value if value > 0 else None

# ── UDMA die extraction ─────────────────────────────────────────────────────

_UDMA_DIE_RE = re.compile(r"d(\d+)e", re.IGNORECASE)


def _extract_die(udma):
    """Return die number from a UDMA device name, or ``None``.

    ``"ubmac0d0e3"`` → 0, ``"udmac0d1e5"`` → 1.
    """
    m = _UDMA_DIE_RE.search(str(udma or ""))
    return int(m.group(1)) if m else None


# ── macro → EID conversion ──────────────────────────────────────────────────

def macros_to_port_specs(udie, macros_text, machine_type):
    """Convert ``-udie`` + ``-macros`` to a list of ``(die, eid_3rd_group_int)``.

    Parameters
    ----------
    udie : int
        Die index (0 or 1).
    macros_text : str
        Macro range spec, e.g. ``"1-8"`` or ``"0,2,4"``.
    machine_type : str
        Key into ``MACHINE_CONFIGS``.

    Returns
    -------
    list[tuple[int, int, int]]
        Each element is ``(die, eid_3rd_group_hex_value, macro)``.
    """
    cfg = MACHINE_CONFIGS[machine_type]
    macros = parse_range(macros_text)
    return [(udie, udie * cfg["die_offset"] + m * cfg["port_stride"], m) for m in macros]


# ── show-table extraction ───────────────────────────────────────────────────

class PhysicalPortMap:
    """Extract a ``{eid_3rd_group: info}`` mapping from ``urma_admin show`` output.

    Filters by die number in the UDMA device name (endpoint is ignored).
    """

    def __init__(self, machine_type):
        cfg = MACHINE_CONFIGS.get(machine_type)
        if cfg is None:
            raise ValueError(f"unsupported machine_type: {machine_type!r}, "
                             f"expected one of {sorted(MACHINE_CONFIGS)}")
        self.machine_type = machine_type

    def extract(self, show_map_raw):
        """Return ``{eid_3rd_group_int: info_dict}`` for all die-matching rows.

        Each *info_dict* is a copy of the original parser entry with an added
        ``"die"`` key (int) and ``"die_str"`` key (e.g. ``"d0"``).
        """
        seen_eid32 = set()
        ports = {}
        for info in show_map_raw.values():
            eid32 = info.get("eid32", "")
            if eid32 in seen_eid32:
                continue
            seen_eid32.add(eid32)

            die = _extract_die(info.get("udma", ""))
            if die is None:
                continue

            port_num = _eid_port_number(eid32)
            if port_num is None:
                continue

            ports[port_num] = {**info, "die": die, "die_str": f"d{die}"}
        return ports


def _eid_port_number(eid32):
    """Extract the EID 3rd colon-group as int.

    ``"0000:0000:0004:0300:0010:0000:df03:2503"`` → 4
    """
    parts = str(eid32).split(":")
    if len(parts) < 3:
        return None
    try:
        return int(parts[2], 16)
    except ValueError:
        return None


# ── argument validation ─────────────────────────────────────────────────────

def _has_explicit_macros():
    """Return True when ``-macros`` was explicitly passed on the CLI."""
    return any(arg.startswith("-macros") or arg.startswith("--macros")
               for arg in sys.argv[1:])


def validate_phy_port_args(args):
    """Raise ``ValueError`` when ``-machine-type`` / ``-macros`` / ``-mode``
    constraints are violated.  Called early in the execution path."""
    machine_type = getattr(args, "machine_type", None)
    if not machine_type:
        raise ValueError("-machine-type is required for physical-port testing")

    cfg = MACHINE_CONFIGS.get(machine_type)
    if cfg is None:
        raise ValueError(
            f"unsupported -machine-type: {machine_type!r},"
            f"expected one of {sorted(MACHINE_CONFIGS)}")

    if not _has_explicit_macros():
        raise ValueError(
            f"-machine-type {machine_type} requires explicit -macros; "
            f"outgoing-port macros: "
            + ", ".join(f"{k}={v['default_macros']}" for k, v in MACHINE_CONFIGS.items()))

    modes = getattr(args, "bandwidth_modes", None) or []
    mode = modes[0] if modes else str(getattr(args, "mode", "") or "").strip().lower()
    if mode and mode not in cfg["allowed_modes"]:
        raise ValueError(
            f"-machine-type {machine_type} only supports modes "
            f"{sorted(cfg['allowed_modes'])}, got '{mode}'")

    pair_spec = str(getattr(args, "pair_spec", "") or "").strip()
    if not pair_spec:
        return  # no -pair → auto-discover all NPUs later


# ── auto NPU discovery and sequential pairing ───────────────────────────────

def auto_discover_pairs(host_device_pairs=None):
    """Discover all local NPUs and pair them sequentially: (0,1), (2,3), …

    Uses ``get_host_and_device_pairs()`` to enumerate available NPU ranks.
    If the total count is odd, the last unpaired rank is silently ignored.

    Returns
    -------
    list[dict]
        Base pairs suitable for :func:`resolve_physical_port_pairs`.
        Each pair carries the same fields as ``plan_eid_pairs`` output
        (kind, scope, runner, client/server rank/target/eid32/execute_eid).
    """
    from sprinkler.config.host_device_pairs import get_host_and_device_pairs

    host_pairs = host_device_pairs if host_device_pairs is not None else get_host_and_device_pairs()
    ranks = sorted(host_pairs.keys())
    if len(ranks) % 2 != 0:
        ranks = ranks[:-1]

    pairs = []
    for i in range(0, len(ranks), 2):
        c_rank, s_rank = ranks[i], ranks[i + 1]
        c_eid = RouteConf.format_eid32(host_pairs[c_rank][1])
        s_eid = RouteConf.format_eid32(host_pairs[s_rank][1])
        pairs.append(pair_result(
            "intra_d2d", "intra", "npu",
            client={"rank": c_rank, "target": f"NPU{c_rank}",
                    "eid32": c_eid, "execute_eid": c_eid},
            server={"rank": s_rank, "target": f"NPU{s_rank}",
                    "eid32": s_eid, "execute_eid": s_eid},
            link="auto", ok=True, reason="ready"))
    return pairs


# ── conflict-free batch partitioning ─────────────────────────────────────────

def partition_non_conflicting(base_pairs):
    """Split base pairs into batches where no two pairs in the same batch share an NPU.

    Uses greedy graph colouring: iterate pairs in order, assign each to the
    first batch whose existing NPU set has no overlap with the pair's NPUs.

    Examples::

        [0-1, 2-3, 4-5, 6-7]  → [[0-1, 2-3, 4-5, 6-7]]       # 1 batch
        [1-2, 2-3, 3-4, 4-5]  → [[1-2, 3-4], [2-3, 4-5]]      # 2 batches
        [0-1, 1-2, 2-3]       → [[0-1, 2-3], [1-2]]            # 2 batches

    Returns
    -------
    list[list[dict]]
        Each inner list is a conflict-free batch of base pairs.
    """
    batches = []       # list of (npu_set, pair_list)
    for pair in base_pairs:
        npus = set()
        c_rank = pair.get("client_rank")
        s_rank = pair.get("server_rank")
        if c_rank is not None:
            npus.add(c_rank)
        if s_rank is not None:
            npus.add(s_rank)
        placed = False
        for batch_npus, batch_pairs in batches:
            if not batch_npus & npus:
                batch_npus |= npus
                batch_pairs.append(pair)
                placed = True
                break
        if not placed:
            batches.append((set(npus), [pair]))
    return [batch_pairs for _, batch_pairs in batches]


# ── pair expansion ──────────────────────────────────────────────────────────

def resolve_physical_port_pairs(base_pairs, resolver, args, target_specs=None):
    """Expand base pairs into per-physical-port pairs.

    1. Convert ``-udie`` + ``-macros`` to target ``(die, eid_3rd)`` specs
       (or use *target_specs* if provided).
    2. For each base pair, fetch (or reuse cached) ``urma_admin show`` via
       *resolver* and extract all die-matching rows.
    3. For each target spec, match against the extracted port map on both
       client and server.  Matched → create pair; unmatched → warn-and-skip
       (appears as a FAIL result).

    Parameters
    ----------
    target_specs : list[tuple[int, int]] | None
        If given, overrides the specs derived from ``args.udie`` / ``args.macros``.
        Useful for round-by-round sequential execution.
    """
    machine_type = getattr(args, "machine_type", None)
    if target_specs is None:
        udie = int(getattr(args, "udie", 0) or 0)
        macros_text = str(getattr(args, "macros", "") or "").strip()
        target_specs = macros_to_port_specs(udie, macros_text, machine_type)
    port_map = PhysicalPortMap(machine_type)

    expanded = []
    for base_pair in base_pairs:
        if not base_pair.get("ok", True):
            expanded.append(base_pair)
            continue
        client_side = resolver.side(base_pair, "client")
        server_side = resolver.side(base_pair, "server")
        client_show = resolver.show_map(client_side)
        server_show = resolver.show_map(server_side)

        client_ports = port_map.extract(client_show)
        server_ports = port_map.extract(server_show)

        expanded.extend(
            _expand_one_pair(base_pair, target_specs, client_ports, server_ports))
    return expanded


def _expand_one_pair(base_pair, target_specs, client_ports, server_ports):
    """Generate one pair dict per matched physical port for a single base pair.

    Ports that exist in ``target_specs`` but not in both client/server show
    tables produce a not-ok pair (warn-and-skip in results).
    """
    pairs = []
    for die, eid_3rd, macro in target_specs:
        c_info = client_ports.get(eid_3rd)
        s_info = server_ports.get(eid_3rd)
        if not c_info or not s_info:
            missing_sides = []
            if not c_info:
                missing_sides.append("client")
            if not s_info:
                missing_sides.append("server")
            pair = dict(base_pair, ok=False, rc=2, error_type="physical_port",
                        reason=f"port 0x{eid_3rd:04x} (d{die}) not in "
                               f"urma_admin show on {','.join(missing_sides)}",
                        physical_port=eid_3rd, udie=f"d{die}", macro=macro)
            pairs.append(pair)
            continue
        pair = dict(base_pair)
        pair["client_eid32"] = c_info["eid32"]
        pair["server_eid32"] = s_info["eid32"]
        pair["physical_port"] = eid_3rd
        pair["udie"] = c_info.get("die_str", f"d{die}")
        pair["macro"] = macro
        pairs.append(pair)
    return pairs
