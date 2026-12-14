"""Physical-port EID discovery and pair expansion for per-port bandwidth testing.

This module is the single source of truth for:
  - machine-type → die / port whitelist / mode config
  - parsing ``-phy-port`` value (dXpY / dXpMN / dXp0xHHHH / default)
  - extracting physical port entries from urma_admin show output
  - expanding a base pair into N per-physical-port pairs

It does NOT own execution logic; callers in runner.py / command_preview.py
drive the actual traffic or command preview.
"""

import re

# ── machine-type configuration ──────────────────────────────────────────────
#   die_offset    : hex offset per die (0x40); d1 base = 0x40, d2 base = 0x80.
#   port_stride   : multiplier per machine port number; A5=1, A6=2.
#   d0_ports      : default whitelist of EID 3rd-group values for die 0.
#   allowed_modes : bandwidth modes that support physical-port testing.
#
#   Formula: eid_3rd = die * die_offset + M * port_stride
#     A5 d0pM1 = 0*0x40 + 1*1 = 0x0001    A5 d1pM4 = 1*0x40 + 4*1 = 0x0044
#     A6 d0pM1 = 0*0x40 + 1*2 = 0x0002    A6 d1pM4 = 1*0x40 + 4*2 = 0x0048

MACHINE_CONFIGS = {
    "a5_server": {
        "die_offset": 0x40,
        "port_stride": 1,
        "d0_ports": [0x0001, 0x0002, 0x0003, 0x0004,
                     0x0005, 0x0006, 0x0007, 0x0008],
        "allowed_modes": {"xd2d"},
    },
    "a6_server": {
        "die_offset": 0x40,
        "port_stride": 2,
        "d0_ports": [0x0000, 0x0002, 0x0004, 0x0006,
                     0x0008, 0x000A, 0x000C, 0x000E],
        "allowed_modes": {"d2d"},
    },
}

# ── UDMA die extraction ─────────────────────────────────────────────────────
#   UDMA names follow ``u{bm,dm}ac{chip}d{die}e{endpoint}``
#   e.g. ``ubmac0d0e3`` → die 0, ``udmac0d1e5`` → die 1.

_UDMA_DIE_RE = re.compile(r"d(\d+)e", re.IGNORECASE)


def _extract_die(udma):
    """Return die number from a UDMA device name, or ``None``."""
    m = _UDMA_DIE_RE.search(str(udma or ""))
    return int(m.group(1)) if m else None


# ── port-spec parsing ───────────────────────────────────────────────────────
#   Spec format (comma-separated):
#     d0pM2        machine port number → die*0x40 + M*stride
#     d1p0x003F    exact hex with 0x prefix
#     d0p3f        exact hex without prefix
#   Special value "all" → default d0 whitelist.

_PORT_SPEC_RE = re.compile(
    r"d(\d+)p(0x[0-9a-fA-F]+|[mM]\d+|[0-9a-fA-F]+)", re.IGNORECASE)


def parse_phy_port_value(spec_text, machine_type):
    """Parse ``-phy-port`` value into a list of ``(die, eid_3rd_group_int)`` tuples.

    *spec_text* = ``"all"`` or ``None`` → default d0 whitelist.
    Otherwise comma-separated ``dXpY`` tokens.
    """
    cfg = MACHINE_CONFIGS.get(machine_type)
    if cfg is None:
        raise ValueError(f"unsupported machine_type: {machine_type!r}")

    if not spec_text or spec_text.lower() == "all":
        return [(0, port) for port in cfg["d0_ports"]]

    results = []
    for token in spec_text.split(","):
        token = token.strip()
        if not token:
            continue
        m = _PORT_SPEC_RE.fullmatch(token)
        if not m:
            raise ValueError(
                f"invalid port spec: {token!r}; "
                f"expected dXpMN / dXp0xHHHH / dXpHH  (e.g. d0pM0, d1p0x0044, d0p3f)")
        die = int(m.group(1))
        port_text = m.group(2)

        if port_text[0].lower() == "m":
            m_val = int(port_text[1:])
            eid_3rd = die * cfg["die_offset"] + m_val * cfg["port_stride"]
        elif port_text.lower().startswith("0x"):
            eid_3rd = int(port_text, 16)
        else:
            eid_3rd = int(port_text, 16)

        results.append((die, eid_3rd))

    if not results:
        raise ValueError("empty -phy-port spec")
    return results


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

def validate_phy_port_args(args):
    """Raise ``ValueError`` when ``-phy_port`` / ``-machine_type`` / ``-mode``
    constraints are violated.  Called early in the execution path."""
    machine_type = getattr(args, "machine_type", None)
    if not machine_type:
        raise ValueError("-phy_port requires -machine_type (a5_server / a6_server)")

    cfg = MACHINE_CONFIGS.get(machine_type)
    if cfg is None:
        raise ValueError(f"unsupported -machine_type: {machine_type!r}")

    modes = getattr(args, "bandwidth_modes", None) or []
    mode = modes[0] if modes else str(getattr(args, "mode", "") or "").strip().lower()
    if mode and mode not in cfg["allowed_modes"]:
        raise ValueError(
            f"-phy_port on {machine_type} only supports modes "
            f"{sorted(cfg['allowed_modes'])}, got '{mode}'")

    pair_spec = str(getattr(args, "pair_spec", "") or "").strip()
    if not pair_spec:
        raise ValueError("-phy_port requires -pair (e.g. -pair 1-2)")


# ── pair expansion ──────────────────────────────────────────────────────────

def resolve_physical_port_pairs(base_pairs, resolver, args):
    """Expand base pairs into per-physical-port pairs.

    1. Parse ``-phy-port`` value into target ``(die, eid_3rd)`` specs.
    2. For each base pair, fetch (or reuse cached) ``urma_admin show`` via
       *resolver* and extract all die-matching rows.
    3. For each target spec, match against the extracted port map on both
       client and server.  Matched → create pair; unmatched → warn-and-skip
       (appears as a FAIL result).
    """
    machine_type = getattr(args, "machine_type", None)
    phy_port_spec = str(getattr(args, "phy_port", "all") or "all").strip()
    target_specs = parse_phy_port_value(phy_port_spec, machine_type)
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
    for die, eid_3rd in target_specs:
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
                        physical_port=eid_3rd, udie=f"d{die}")
            pairs.append(pair)
            continue
        pair = dict(base_pair)
        pair["client_eid32"] = c_info["eid32"]
        pair["server_eid32"] = s_info["eid32"]
        pair["physical_port"] = eid_3rd
        pair["udie"] = c_info.get("die_str", f"d{die}")
        pairs.append(pair)
    return pairs
