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

from sprinkler.auto.bandwidth.common.pairs import pair_result
from sprinkler.auto.bandwidth.common.route_conf import RouteConf
from sprinkler.base.ranges import parse_range

# ── machine-type configuration ──────────────────────────────────────────────
#   die_offset    : hex offset per die (0x40); d1 base = 0x40, d2 base = 0x80.
#   port_stride   : multiplier per macro number; A5=1, A6=2.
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
        "allowed_modes": {"xd2d"},
        "net_layer": 1,
    },
    "a6_server": {
        "die_offset": 0x40,
        "port_stride": 2,
        "allowed_modes": {"d2d"},
        "net_layer": 0,
    },
}

def default_mode_for_machine(machine_type):
    """Return the single allowed bandwidth mode for a machine type, or ""."""
    cfg = MACHINE_CONFIGS.get(machine_type or "")
    modes = sorted(cfg["allowed_modes"]) if cfg else []
    return modes[0] if len(modes) == 1 else ""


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

def macros_to_port_specs(udie, macros, machine_type):
    """Convert ``udie`` + macro list to a list of ``(die, eid_3rd, macro)`` tuples.

    Parameters
    ----------
    udie : int
        Die index (0 or 1).
    macros : str | list[int]
        Macro range spec string (e.g. ``"1-8"``) or pre-parsed int list.
    machine_type : str
        Key into ``MACHINE_CONFIGS``.

    Returns
    -------
    list[tuple[int, int, int]]
        Each element is ``(die, eid_3rd_group_hex_value, macro)``.
    """
    cfg = MACHINE_CONFIGS[machine_type]
    macro_list = parse_range(macros) if isinstance(macros, str) else list(macros)
    return [(udie, udie * cfg["die_offset"] + m * cfg["port_stride"], m) for m in macro_list]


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


# ── CLI flag detection ───────────────────────────────────────────────────────

def _has_explicit_option(args, attr, flag):
    explicit = getattr(args, attr, None)
    if explicit is not None:
        return bool(explicit)
    from sprinkler.utils.utils import argv_has_flag
    return argv_has_flag(flag)


def _has_explicit_macros(args=None):
    return _has_explicit_option(args, "_macros_explicit", "-macros")


def _has_explicit_udie(args=None):
    return _has_explicit_option(args, "_udie_explicit", "-udie")


# ── rootinfo-based port discovery ────────────────────────────────────────────

def _parse_rootinfo_ports(addr_entries, machine_type):
    """Parse raw rootinfo ``rank_addr_list`` entries into ``{udie: sorted_macro_list}``.

    Port strings in rootinfo have format ``"X/Y"`` where X = udie, Y = port number.
    The port number may be a macro number directly (A5, A6 old) or a raw port
    value that needs dividing by ``port_stride`` (A6 new).

    Detection heuristic: if **all** port numbers across all entries are multiples
    of ``port_stride`` **and** max(port_number) > max plausible macro, the values
    are raw port numbers; otherwise they are macro numbers.
    """
    cfg = MACHINE_CONFIGS.get(machine_type)
    if cfg is None:
        return {}
    stride = cfg["port_stride"]

    # Collect (udie, port_number) from all addr entries
    raw = []
    for addr in addr_entries:
        for port_str in addr.get("ports") or []:
            parts = str(port_str).split("/")
            if len(parts) != 2:
                continue
            try:
                udie_val, port_num = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            raw.append((udie_val, port_num))

    if not raw:
        return {}

    # Detect format: are port numbers raw (need stride division) or already macros?
    all_port_nums = [pn for _, pn in raw]
    is_raw_format = (stride > 1
                     and all(pn % stride == 0 for pn in all_port_nums)
                     and max(all_port_nums) >= stride * 8)

    result = {}
    for udie_val, port_num in raw:
        macro = port_num // stride if is_raw_format else port_num
        result.setdefault(udie_val, set()).add(macro)
    return {udie: sorted(macros) for udie, macros in sorted(result.items())}


def discover_port_specs(args, run_log, topology=None):
    """Discover physical port specs from rootinfo, applying user overrides.

    Parameters
    ----------
    args : namespace
    run_log : RunLog instance with ``.info()`` / ``.log(level, msg)``

    Returns
    -------
    list[tuple[int, list[int]]]
        Each element is ``(udie, macro_list)``.  The list drives the outer
        execution loop in runner.py.
    """
    import json
    from pathlib import Path
    from sprinkler.auto.bandwidth.common import DEFAULT_ROOTINFO
    from sprinkler.auto.bandwidth.topology.rootinfo import RootInfoTopology

    machine_type = getattr(args, "machine_type", None)
    cfg = MACHINE_CONFIGS.get(machine_type or "")
    if cfg is None:
        return []

    # Try loading rootinfo; fall back to empty discovery on failure
    discovered = {}
    try:
        if topology is not None:
            root_data = getattr(topology, "_root_data", None)
        else:
            root_data = json.loads(
                Path(DEFAULT_ROOTINFO).expanduser().read_text(encoding="utf-8", errors="ignore"))
        if root_data is None:
            raise ValueError("rootinfo unavailable")
        addr_entries = RootInfoTopology.rank_port_entries(root_data, cfg["net_layer"])
        discovered = _parse_rootinfo_ports(addr_entries, machine_type)
    except (OSError, ValueError):
        pass  # rootinfo unavailable — rely on user input

    has_udie = _has_explicit_udie(args)
    has_macros = _has_explicit_macros(args)
    user_udie = int(getattr(args, "udie", 0) or 0)
    user_macros_text = str(getattr(args, "macros", "") or "").strip()

    if discovered:
        avail_text = ", ".join(
            f"udie={u} macros={ms}" for u, ms in sorted(discovered.items()))
    else:
        avail_text = "none (rootinfo unavailable)"
    run_log.info(f"discover_port_specs: available ports: {avail_text}")

    if not has_udie and not has_macros:
        # Case 1: no user input → use all discovered ports
        if discovered:
            return list(discovered.items())
        raise ValueError(
            f"-machine-type {machine_type}: rootinfo unavailable and neither "
            f"-udie nor -macros specified")

    if has_udie and not has_macros:
        # Case 2: only -udie → use discovered macros for that udie
        if user_udie in discovered:
            return [(user_udie, discovered[user_udie])]
        if discovered:
            raise ValueError(
                f"-udie {user_udie} not found in rootinfo; "
                f"available: {avail_text}")
        raise ValueError(
            f"-udie {user_udie} specified but rootinfo unavailable and "
            f"-macros not specified")

    if has_macros and not has_udie:
        # Case 3: only -macros → intersect with discovered per udie
        user_macros = parse_range(user_macros_text)
        if discovered:
            result = []
            for udie in sorted(discovered):
                valid = [m for m in user_macros if m in discovered[udie]]
                if valid:
                    result.append((udie, valid))
                else:
                    run_log.log("WARN",
                        f"udie={udie}: -macros {user_macros} has no overlap "
                        f"with valid {discovered[udie]}, skipped")
            if not result:
                raise ValueError(
                    f"-macros {user_macros_text} has no overlap with any "
                    f"discovered port; available: {avail_text}")
            return result
        # No rootinfo: default to udie=0 (matches old behaviour)
        return [(0, user_macros)]

    # Case 4: both specified → use as-is, warn about unrecognised macros
    user_macros = parse_range(user_macros_text)
    if discovered and user_udie in discovered:
        missing = [m for m in user_macros if m not in discovered[user_udie]]
        if missing:
            run_log.log("WARN",
                f"udie={user_udie}: macros {missing} not in discovered "
                f"{discovered[user_udie]}, will attempt anyway")
    return [(user_udie, user_macros)]


# ── argument validation ─────────────────────────────────────────────────────

def validate_phy_port_args(args):
    """Raise ``ValueError`` when ``-machine-type`` / ``-mode`` constraints
    are violated.  Called early in the execution path."""
    machine_type = getattr(args, "machine_type", None)
    if not machine_type:
        raise ValueError("-machine-type is required for physical-port testing")

    cfg = MACHINE_CONFIGS.get(machine_type)
    if cfg is None:
        raise ValueError(
            f"unsupported -machine-type: {machine_type!r}, "
            f"expected one of {sorted(MACHINE_CONFIGS)}")

    modes = getattr(args, "bandwidth_modes", None) or []
    mode = modes[0] if modes else str(getattr(args, "mode", "") or "").strip().lower()
    if mode and mode not in cfg["allowed_modes"]:
        raise ValueError(
            f"-machine-type {machine_type} only supports modes "
            f"{sorted(cfg['allowed_modes'])}, got '{mode}'")


# ── auto NPU discovery and sequential pairing ───────────────────────────────

def auto_discover_pairs(host_device_pairs=None, pair_spec=None):
    """Build base pairs from ``/proc/asdrv_ub/pair_info``.

    When *pair_spec* is given (e.g. ``"1-0,2-3"``), use those rank
    combinations.  Otherwise discover all local NPUs and pair them
    sequentially: (0,1), (2,3), … (odd count → last rank ignored).

    Returns
    -------
    list[dict]
        Base pairs suitable for :func:`resolve_physical_port_pairs`.
    """
    from sprinkler.auto.bandwidth.common.pairs import parse_pair_spec
    from sprinkler.config.host_device_pairs import get_host_and_device_pairs

    host_pairs = host_device_pairs if host_device_pairs is not None else get_host_and_device_pairs()

    if pair_spec:
        rank_combos = parse_pair_spec(pair_spec)
    else:
        ranks = sorted(host_pairs.keys())
        if len(ranks) % 2 != 0:
            ranks = ranks[:-1]
        rank_combos = [(ranks[i], ranks[i + 1]) for i in range(0, len(ranks), 2)]

    pairs = []
    for c_rank, s_rank in rank_combos:
        c_vals = host_pairs.get(c_rank)
        s_vals = host_pairs.get(s_rank)
        c_eid = RouteConf.format_eid32(c_vals[1]) if c_vals and len(c_vals) > 1 else ""
        s_eid = RouteConf.format_eid32(s_vals[1]) if s_vals and len(s_vals) > 1 else ""
        ok = bool(c_eid and s_eid)
        pairs.append(pair_result(
            "intra_d2d", "intra", "npu",
            client={"rank": c_rank, "target": f"NPU{c_rank}",
                    "eid32": c_eid, "execute_eid": c_eid},
            server={"rank": s_rank, "target": f"NPU{s_rank}",
                    "eid32": s_eid, "execute_eid": s_eid},
            link="auto", ok=ok,
            reason="ready" if ok else "execute_eid missing"))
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
