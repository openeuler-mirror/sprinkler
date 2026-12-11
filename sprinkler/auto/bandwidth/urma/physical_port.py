"""Physical-port EID discovery and pair expansion for per-port bandwidth testing.

This module is the single source of truth for:
  - machine-type → endpoint / PG-exclusion config
  - extracting physical port entries from urma_admin show output
  - expanding a base xboard pair into N per-physical-port pairs

It does NOT own execution logic; callers in runner.py / command_preview.py
drive the actual traffic or command preview.
"""

from sprinkler.auto.bandwidth.common import is_xboard_pair
from sprinkler.base.ranges import parse_range

# ── machine-type configuration ──────────────────────────────────────────────
#   udma_suffix : the UDMA device-name substring that identifies physical-port
#                 rows in the urma_admin show table (e.g. "d0e3" for A5).
#   pg_values   : set of EID 3rd-group hex values that represent PG (Port Group)
#                 aggregated addresses — these are excluded from physical ports.
#   allowed_modes: bandwidth modes that support physical-port testing on this type.

MACHINE_CONFIGS = {
    "a5_server": {
        "udma_suffix": "d0e3",
        "pg_values": {0x3F},
        "allowed_modes": {"xd2d"},
    },
    "a6_server": {
        "udma_suffix": "d0e2",
        "pg_values": {0x3F},
        "allowed_modes": {"xd2d", "d2d"},
    },
}


class PhysicalPortMap:
    """Extract a {port_number: info} mapping from a raw ``urma_admin show`` parse result.

    Parameters
    ----------
    machine_type : str
        One of the keys in ``MACHINE_CONFIGS``.
    """

    def __init__(self, machine_type):
        cfg = MACHINE_CONFIGS.get(machine_type)
        if cfg is None:
            raise ValueError(f"unsupported machine_type: {machine_type!r}, "
                             f"expected one of {sorted(MACHINE_CONFIGS)}")
        self.udma_suffix = cfg["udma_suffix"]
        self.pg_values = cfg["pg_values"]

    def extract(self, show_map_raw):
        """Return ``{port_number: info}`` from a :class:`UrmaShowParser` result dict.

        ``show_map_raw`` is the dict produced by ``UrmaShowParser.parse()`` and
        cached by ``UrmaShowResolver``; it is keyed by eid32 / clean_hex / suffix4,
        with multiple keys pointing to the same ``info`` dict.

        Only rows whose UDMA name contains ``self.udma_suffix`` are considered.
        PG and base-address rows (port 0 or in ``self.pg_values``) are excluded.
        """
        seen_eid32 = set()
        ports = {}
        for info in show_map_raw.values():
            eid32 = info.get("eid32", "")
            if eid32 in seen_eid32:
                continue
            seen_eid32.add(eid32)

            udma = info.get("udma", "")
            if self.udma_suffix not in udma:
                continue

            port_num = self._eid_port_number(eid32)
            if port_num is None or port_num == 0 or port_num in self.pg_values:
                continue

            ports[port_num] = info
        return ports

    @staticmethod
    def _eid_port_number(eid32):
        """Extract the physical-port number from the 3rd colon-group of an EID.

        ``"0000:0000:0004:0300:0010:0000:df03:2503"`` → 4
        """
        parts = eid32.split(":")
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
    """Expand base xboard pairs into per-physical-port pairs.

    1. For each base pair, fetch (or reuse cached) ``urma_admin show`` output
       via *resolver* for both client and server NPUs.
    2. Use :class:`PhysicalPortMap` to extract physical-port entries.
    3. Clone the base pair once per matching port, replacing ``client_eid32``
       / ``server_eid32`` with the per-port EID.

    The returned pairs can be passed directly to
    ``UrmaShowResolver.fill()`` → ``UrmaCommandBuilder`` →
    ``UrmaTrafficRunner`` without any further transformation, because
    the per-port EIDs are already present in the cached show table.
    """
    machine_type = getattr(args, "machine_type", None)
    phy_port_spec = str(getattr(args, "phy_port", "all") or "all").strip()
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

        expanded.extend(_expand_one_pair(
            base_pair, phy_port_spec, client_ports, server_ports))
    return expanded


def _expand_one_pair(base_pair, phy_port_spec, client_ports, server_ports):
    """Generate one pair dict per physical port for a single base pair."""
    available = sorted(set(client_ports) & set(server_ports))
    if not available:
        pair = dict(base_pair, ok=False, rc=2, error_type="physical_port",
                    reason="no common physical ports between client and server")
        return [pair]

    if phy_port_spec.lower() == "all":
        requested = available
    else:
        requested = parse_range(phy_port_spec)
        invalid = sorted(set(requested) - set(available))
        if invalid:
            raise ValueError(
                f"physical port(s) {invalid} not available on both NPUs; "
                f"available: {available}")

    pairs = []
    for port in sorted(requested):
        c_info = client_ports[port]
        s_info = server_ports[port]
        pair = dict(base_pair)
        pair["client_eid32"] = c_info["eid32"]
        pair["server_eid32"] = s_info["eid32"]
        pair["physical_port"] = port
        pairs.append(pair)
    return pairs
