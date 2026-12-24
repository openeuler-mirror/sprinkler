"""EID pair planning for URMA bandwidth."""

import copy
import json
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from sprinkler.auto.bandwidth.topology.inventory import ClusterInventoryBuilder, ClusterPairBuilder, ClusterInventoryCollector, remote_inventory_parts, local_xboard_pairs, local_xboard_pairs_from_inventory, local_plane_pairs
from sprinkler.auto.bandwidth.common import unique_ints, int_value, pair_result, xboard_pair_result, is_xboard_pair, display_reason, display_link, pair_flow_text, has_link_distinction, has_target_selector, args_mode_list, args_link_mode, selected_xboard_pairs, parse_pair_spec, DEFAULT_ROOTINFO, _is_ipv4, alltoall_enabled
from sprinkler.auto.bandwidth.common import mode_list
from sprinkler.auto.bandwidth.topology.rootinfo import RootInfoTopology
from sprinkler.auto.bandwidth.common.route_conf import RouteConf
from sprinkler.base.log import RunLog
from sprinkler.base.ranges import parse_range
from sprinkler.connect.base import ResultProcessor
from sprinkler.connect.ssh import SSHOSConnector
from sprinkler.connect.targets import TargetContext
from sprinkler.config.host_device_pairs import get_host_and_device_pairs
from sprinkler.cli_adapter import request_from_args
from sprinkler.concurrency import run_parallel
from sprinkler.execution import RunRequest, RunResult, register_feature, run_feature
from sprinkler.utils.utils import env_json_b64

XBOARD_D2D_SOURCE_ERROR = "xd2d/ubg requires local rootinfo or CPU OS targets via -sp/-ca/-node/-ip"
MODE_KIND = {"h2d": "intra_h2d", "d2h": "intra_d2h", "d2d": "intra_d2d"}
PAIR_RANK_KEYS = {"intra_h2d": ("server_rank",), "intra_d2h": ("client_rank",),
                  "intra_d2d": ("client_rank", "server_rank"), "xboard_d2d": ("server_rank",)}

def no_topo_mapping(pair):
    return (str(pair.get("link") or "").lower() == "no_topo_mapping"
            or str(pair.get("reason") or "").lower() == "no_topo_mapping")

def partition_executable_pairs(pairs):
    items = list(pairs)
    runnable = [pair for pair in items if not no_topo_mapping(pair)]
    return runnable, len(items) - len(runnable)

def deduplicate_d2d_pairs(pairs):
    """去重: 每条无向 D2D 边只保留一份, 避免 A->B / B->A 重复打印.
    intra_d2d 按 link + 无向 rank 对去重(A5 原有 topo 单链路行为不变,
    A6 的 U0/U1 同平面配对不会被合并); xboard_d2d 按 link + 无向端点对
    (machine, rank) 去重."""
    seen = set()
    result = []
    for pair in pairs:
        kind = str(pair.get("kind") or "")
        client = int_value(pair.get("client_rank"))
        server = int_value(pair.get("server_rank"))
        if kind == "intra_d2d" and client is not None and server is not None:
            key = (kind, display_link(pair.get("link")), min(client, server), max(client, server))
        elif kind == "xboard_d2d" and client is not None and server is not None:
            left = (str(pair.get("client_machine") or ""), client)
            right = (str(pair.get("server_machine") or ""), server)
            key = (kind, display_link(pair.get("link")), tuple(sorted((left, right))))
        else:
            key = None
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        result.append(pair)
    return result

def eid32(values, index):
    if len(values) <= index:
        return ""
    return RouteConf.format_eid32(values[index])

def host_device_eid_pairs(mode, ranks, host_device_pairs):
    pairs = []
    selected = set(int(rank) for rank in ranks)
    for rank, values in sorted(host_device_pairs.items()):
        rank = int(rank)
        if selected and rank not in selected:
            continue

        host_eid = eid32(values, 0)
        npu_eid = eid32(values, 1)
        host = {"rank": rank, "target": "CPU", "eid32": host_eid}
        npu = {"rank": rank, "target": f"NPU{rank}", "eid32": npu_eid, "execute_eid": npu_eid}
        # 当EID不可用且值是合法IPv4(静态配置场景)时, 携带原始IPv4供h2d ping用
        raw_npu = str(values[1]).strip() if len(values) > 1 else ""
        if not npu_eid and _is_ipv4(raw_npu):
            npu["ipv4"] = raw_npu
        client, server, runner = (npu, host, "npu") if mode == "d2h" else (host, npu, "host")
        # EID缺失但携带静态IPv4时, 该pair仍可ping(走IPv4),
        ok = bool(host_eid and npu_eid) or bool(npu.get("ipv4"))
        reason = "ready" if ok else "eid missing"
        pairs.append(pair_result(f"intra_{mode}", "intra", runner, client=client, server=server,
                                 link="topo", ok=ok, reason=reason))
    return pairs

def custom_d2d_eid_pairs(topology, custom_pairs, host_pairs=None, link_mode="all"):
    inventory = ClusterInventoryBuilder().from_topology(None, topology, host_pairs)
    builder = ClusterPairBuilder(inventory, [inventory])
    topology_ranks = set(topology.entries.keys())
    pairs = []
    for client_rank, server_rank in custom_pairs:
        if client_rank not in topology_ranks or server_rank not in topology_ranks:
            missing = [r for r in [client_rank, server_rank] if r not in topology_ranks]
            pairs.append(pair_result("intra_d2d", "intra", "npu",
                                     client={"rank": client_rank, "target": f"NPU{client_rank}", "eid32": "", "execute_eid": ""},
                                     server={"rank": server_rank, "target": f"NPU{server_rank}", "eid32": "", "execute_eid": ""},
                                     link="", ok=False, reason=f"rank {missing} not in topology (available: {sorted(topology_ranks)})", execution_status="skipped"))
            continue
        if topology.direct_pair(client_rank, server_rank):
            plane_pairs = local_plane_pairs(topology, inventory, client_rank, server_rank,
                                            "one-to-many", link_mode)
            if plane_pairs:
                pairs.extend(plane_pairs)
                continue
            source = topology.route_endpoint("NPU", client_rank, topology.adjacency.get((client_rank, server_rank), ""))
            destination = topology.route_endpoint("NPU", server_rank, topology.adjacency.get((server_rank, client_rank), ""))
            link = "topo"
            no_topo = False
        else:
            client_rank_info = builder.rank_info(inventory, client_rank)
            server_rank_info = builder.rank_info(inventory, server_rank)
            links = builder.selected_links(client_rank_info, server_rank_info, "all")
            if not links:
                pairs.append(pair_result("intra_d2d", "intra", "npu",
                                         client={"rank": client_rank, "target": f"NPU{client_rank}", "eid32": "", "execute_eid": ""},
                                         server={"rank": server_rank, "target": f"NPU{server_rank}", "eid32": "", "execute_eid": ""},
                                         link="", ok=False, reason="no_topo_mapping", execution_status="skipped"))
                continue
            link = links[0]
            pair_data = builder.pair("local", 0, client_rank, server_rank, link, inventory,
                                     client_rank_info, server_rank_info, "one-to-many")
            if pair_data:
                pairs.append(pair_data[0])
            continue
        ok = bool(source.eid32 and destination.eid32)
        no_topo = not ok
        reason = "ready" if ok else "no_topo_mapping"
        rank_items = {int(item["rank"]): item for item in inventory.get("ranks") or []}
        client_item = rank_items.get(client_rank, {})
        server_item = rank_items.get(server_rank, {})
        client = {"rank": client_rank, "target": f"NPU{client_rank}", "eid32": source.eid32,
                  "execute_eid": client_item.get("execute_eid", source.eid32)}
        server = {"rank": server_rank, "target": f"NPU{server_rank}", "eid32": destination.eid32,
                  "execute_eid": server_item.get("execute_eid", destination.eid32)}
        pairs.append(pair_result("intra_d2d", "intra", "npu", client=client, server=server,
                                 link=link, ok=ok, reason=reason, execution_status="skipped" if no_topo else "planned"))
    return pairs

def custom_xboard_eid_pairs(topology, custom_pairs, link_mode="all", edge_strict=False,
                            inventory=None):
    if inventory is None:
        host_pairs = get_host_and_device_pairs()
        inventory = ClusterInventoryBuilder().from_topology(None, topology, host_pairs)
    builder = ClusterPairBuilder(inventory, [inventory], edge_strict=edge_strict)
    pairs = []
    for client_rank, server_rank in custom_pairs:
        client_rank_info = builder.rank_info(inventory, client_rank)
        server_rank_info = builder.rank_info(inventory, server_rank)
        if not client_rank_info or not server_rank_info:
            pairs.append(xboard_pair_result(
                client={"rank": client_rank, "target": f"NPU{client_rank}", "eid32": "", "execute_eid": ""},
                server={"rank": server_rank, "target": f"NPU{server_rank}", "eid32": "", "execute_eid": ""},
                runner="npu", link="", ok=False, reason="rank not in inventory", execution_status="skipped"))
            continue
        links = builder.selected_links(client_rank_info, server_rank_info, link_mode)
        if not links:
            pairs.append(xboard_pair_result(
                client={"rank": client_rank, "target": f"NPU{client_rank}", "eid32": "", "execute_eid": ""},
                server={"rank": server_rank, "target": f"NPU{server_rank}", "eid32": "", "execute_eid": ""},
                runner="npu", link="", ok=False, reason="no_topo_mapping", execution_status="skipped"))
            continue
        for link in links:
            pair_data = builder.pair("local", 0, client_rank, server_rank, link, inventory,
                                     client_rank_info, server_rank_info, "one-to-many")
            if pair_data:
                pairs.append(pair_data)
    return pairs

def pair_ranks(pair):
    kind = str(pair.get("kind") or "").lower()
    keys = PAIR_RANK_KEYS.get(kind, ())
    return [int_value(pair.get(key)) for key in keys]

def pair_mode(pair, mode):
    from sprinkler.auto.bandwidth.common import XBOARD_MODES
    if is_xboard_pair(pair):
        return mode in XBOARD_MODES
    return str(pair.get("kind") or "").lower() == MODE_KIND.get(mode)

def ranks_from_pairs(pairs):
    return unique_ints(rank for pair in pairs for rank in pair_ranks(pair))

def preview_header(pair, show_link=False):
    if pair.get("kind") == "xboard_inventory_error":
        return f"kind={pair.get('kind') or ''} scope={pair.get('scope') or ''}"
    parts = [f"kind={pair.get('kind') or ''}", f"runner={pair.get('runner') or ''}"]
    link = display_link(pair.get("link"))
    if show_link and link:
        parts.append(f"link={link}")
    return " ".join(parts)

def preview_line(pair):
    if pair.get("kind") == "xboard_inventory_error":
        reason = display_reason(pair.get("reason")) or "inventory failed"
        return f"{pair.get('client_target') or 'client'} reason={reason}"
    line = pair_flow_text(pair, include_eid=True)
    reason = display_reason(pair.get("reason"))
    return f"{line} reason={reason}" if reason else line

@dataclass
class PairPlanSnapshot:
    topology: object
    host_device_pairs: dict
    inventory: dict
    target: object = None


def collect_target_snapshot(target, connection_args):
    manager = SSHOSConnector(args=connection_args, result_processor=ResultProcessor())
    collector = ClusterInventoryCollector(connection_args, manager)
    with closing(manager.connect_client(target)) as client:
        topology, host_device_pairs, inventory = collector.collect_host_with_client(
            client, target, local_fallback=False)
    return PairPlanSnapshot(topology=topology, host_device_pairs=host_device_pairs,
                            inventory=inventory, target=target)


class _RequestTargetContext:
    def __init__(self, targets):
        self._targets = list(targets)

    def get_targets(self, target_type):
        if target_type != "cpu_os":
            raise ValueError(f"unsupported request target type: {target_type}")
        return list(self._targets)


class EidPairPlanContext:
    def __init__(self, args, run_log=None):
        self.args = args
        self.request = None
        self.targets = None
        self.snapshot = None
        self.run_log = run_log
        self.remote_selected = has_target_selector(args)
        self.local_selection = str(getattr(args, "local", "") or "").strip()
        self._init_fields()

    @classmethod
    def from_request(cls, request, run_log=None, options=None):
        self = cls.__new__(cls)
        self.args = SimpleNamespace(**dict(options if options is not None else request.options))
        self.request = request
        self.targets = tuple(request.targets)
        self.snapshot = None
        self.run_log = run_log
        self.remote_selected = any(not target.is_local for target in self.targets)
        self.local_selection = ""
        self._init_fields()
        return self

    @classmethod
    def from_snapshot(cls, snapshot, options, run_log=None):
        self = cls.__new__(cls)
        self.args = SimpleNamespace(**dict(options or {}))
        self.request = None
        self.targets = None
        self.snapshot = snapshot
        self.run_log = run_log
        self.remote_selected = False
        self.local_selection = ""
        self._init_fields()
        return self

    def _connector_args(self):
        if self.request is None:
            return self.args
        return SimpleNamespace(
            timeout=self.request.timeout,
            connect_timeout=self.request.connect_timeout,
            parallel=self.request.parallel,
        )

    def _target_context(self):
        if self.request is not None:
            return _RequestTargetContext(self.targets)
        return TargetContext(self.args)

    def _local_topology(self):
        if self.snapshot is not None:
            return self.snapshot.topology
        return RootInfoTopology.load(Path(DEFAULT_ROOTINFO).expanduser())

    def _init_fields(self):
        self.mode_values = args_mode_list(self.args)
        self.mode_label = ",".join(self.mode_values)
        self.rank_spec = str(getattr(self.args, "rank", "") or "").strip()
        self.link_mode = args_link_mode(self.args)
        self.same_plane = bool(getattr(self.args, "same_plane", False))
        self.all2all = alltoall_enabled(self.args)
        self.server_rank_spec = str(getattr(self.args, "server_rank", "") or "").strip()

    def plan(self):
        result = self._plan_impl()
        if self.snapshot is not None and self.snapshot.target is not None:
            for pair in result[2]:
                if not is_xboard_pair(pair):
                    pair["execution_host"] = self.snapshot.target.host
        return result

    def _plan_impl(self):
        remote_plan = self.load_remote_plan()
        d2d_xboard = (self.mode_values == ["d2d"]
                      and str(getattr(self.args, "xboard_pair_spec", "") or "").strip()
                      and not str(getattr(self.args, "pair_spec", "") or "").strip())
        if self.mode_values[0] in {"xd2d", "ubg"} or d2d_xboard:
            return self.xboard_plan(remote_plan)

        if remote_plan.get("eid_pairs"):
            pairs = self.remote_pairs(remote_plan)
            ranks = self.ranks(remote_plan=remote_plan, pairs=pairs)
            return None, ranks, pairs

        if self.snapshot is not None:
            host_pairs = (self.snapshot.host_device_pairs
                          if {"h2d", "d2h", "d2d"} & set(self.mode_values) else {})
            topology = self.snapshot.topology if "d2d" in self.mode_values else None
        else:
            host_pairs = get_host_and_device_pairs() if {"h2d", "d2h", "d2d"} & set(self.mode_values) else {}
            topology = RootInfoTopology.load(Path(DEFAULT_ROOTINFO).expanduser()) if "d2d" in self.mode_values else None
        ranks = self.ranks(topology=topology, host_pairs=host_pairs)
        pairs = []
        for mode in self.mode_values:
            if mode in {"h2d", "d2h"}:
                pairs += host_device_eid_pairs(mode, ranks, host_pairs)
            elif mode == "d2d":
                pair_spec = str(getattr(self.args, "pair_spec", "") or "").strip()
                if pair_spec:
                    custom_pairs = parse_pair_spec(pair_spec)
                    pairs += custom_d2d_eid_pairs(topology, custom_pairs, host_pairs, self.link_mode)
                else:
                    inventory = (self.snapshot.inventory if self.snapshot is not None else
                                 ClusterInventoryBuilder().from_topology(None, topology, host_pairs))
                    pairs += local_xboard_pairs_from_inventory(topology, inventory, ranks, link_mode=self.link_mode,
                                                               d2d_mode=getattr(self.args, "d2d_mode", "one-to-many"),
                                                               master_rank=getattr(self.args, "d2d_main", None))
            else:
                raise ValueError(XBOARD_D2D_SOURCE_ERROR)
        return None, ranks, pairs

    def xboard_plan(self, remote_plan):
        from sprinkler.auto.bandwidth.common import XBOARD_MODES
        xboard_pair_spec = str(getattr(self.args, "xboard_pair_spec", "") or "").strip()
        if xboard_pair_spec:
            custom_pairs = parse_pair_spec(xboard_pair_spec)
            edge_strict = self.mode_values == ["d2d"]
            if self.remote_selected:
                pairs = self._xboard_pairs_from_remote_inventory(custom_pairs)
            else:
                topology = self._local_topology()
                pairs = custom_xboard_eid_pairs(topology, custom_pairs, self.link_mode,
                                                edge_strict=edge_strict,
                                                inventory=(self.snapshot.inventory if self.snapshot else None))
            from sprinkler.auto.bandwidth.common import validate_xboard_pairs
            validate_xboard_pairs(pairs)
            return None, ranks_from_pairs(pairs), pairs

        if not remote_plan:
            if not self.remote_selected and not self.local_selection:
                pair_spec = str(getattr(self.args, "pair_spec", "") or "").strip()
                topology = self._local_topology()
                if pair_spec:
                    custom_pairs = parse_pair_spec(pair_spec)
                    pairs = custom_xboard_eid_pairs(topology, custom_pairs, self.link_mode,
                                                    edge_strict=(self.mode_values == ["d2d"]),
                                                    inventory=(self.snapshot.inventory if self.snapshot else None))
                    from sprinkler.auto.bandwidth.common import validate_xboard_pairs
                    validate_xboard_pairs(pairs)
                    return None, ranks_from_pairs(pairs), pairs
                ranks = parse_range(self.rank_spec) if self.rank_spec else []
                server_ranks = parse_range(self.server_rank_spec) if self.server_rank_spec else None
                if self.snapshot is not None:
                    pairs = local_xboard_pairs_from_inventory(
                        self.snapshot.topology, self.snapshot.inventory, ranks,
                        self.link_mode, self.same_plane, self.all2all,
                        getattr(self.args, "d2d_mode", "one-to-many"),
                        getattr(self.args, "d2d_main", None), server_ranks,
                        force_xboard=True)
                else:
                    pairs = local_xboard_pairs(ranks, self.link_mode, self.same_plane, self.all2all,
                                               getattr(self.args, "d2d_mode", "one-to-many"),
                                               getattr(self.args, "d2d_main", None), server_ranks,
                                               force_xboard=True)
                from sprinkler.auto.bandwidth.common import validate_xboard_pairs
                validate_xboard_pairs(pairs)
                return None, ranks or ranks_from_pairs(pairs), pairs
            return self.selected_target_plan()

        pairs = [dict(pair) for pair in remote_plan.get("eid_pairs") or [] if is_xboard_pair(pair)]
        if pairs:
            ranks = self.ranks(remote_plan=remote_plan, pairs=pairs)
            pairs = selected_xboard_pairs(pairs, ranks=ranks, link_mode=self.link_mode,
                                          same_plane=self.same_plane, all2all=self.all2all)
        else:
            pairs = self.inventory_pairs(remote_plan)
            ranks = self.ranks(remote_plan=remote_plan, pairs=pairs)
        from sprinkler.auto.bandwidth.common import validate_xboard_pairs
        validate_xboard_pairs(pairs)
        return None, ranks, pairs

    def _xboard_pairs_from_remote_inventory(self, custom_pairs):
        context = self._target_context()
        connection_args = self._connector_args()
        manager = SSHOSConnector(args=connection_args, result_processor=ResultProcessor())
        collector = ClusterInventoryCollector(connection_args, manager)
        plans = []
        if self.local_selection:
            servers, clients = context.get_local_targets(), context.get_targets("cpu_os")
            for server in servers:
                key = (server.host, server.port)
                targets = [target for target in clients if (target.host, target.port) != key]
                client = manager.connect_client(server)
                try:
                    plans.append(collector.collect(client, server, targets))
                finally:
                    client.close()
        else:
            plans.append(collector.collect_command_host(context.get_targets("cpu_os")))
        pairs = []
        d2d_style = self.mode_values == ["d2d"]
        for plan in plans:
            local_inventory, target_inventories, errors = remote_inventory_parts(plan)
            if not local_inventory or not target_inventories:
                pairs.extend(errors)
                continue
            builder = ClusterPairBuilder(local_inventory, target_inventories, edge_strict=d2d_style)
            for client_rank, server_rank in custom_pairs:
                server_rank_info = builder.rank_info(local_inventory, server_rank)
                if not server_rank_info:
                    if self.run_log:
                        self.run_log.info(f"xboard_pairs: server_rank={server_rank} not found in local inventory")
                    continue
                client_rank_info = None
                client_machine = "local"
                client_inventory = None
                for idx, target_inv in enumerate(target_inventories):
                    ci = builder.rank_info(target_inv, client_rank)
                    if ci:
                        client_rank_info = ci
                        client_machine = str(target_inv.get("client_machine") or target_inv.get("machine") or f"remote{idx}")
                        client_inventory = target_inv
                        break
                if not client_rank_info:
                    if self.run_log:
                        self.run_log.info(f"xboard_pairs: client_rank={client_rank} not found in target inventories")
                    continue
                if not client_rank_info or not server_rank_info:
                    continue
                links = builder.selected_links(client_rank_info, server_rank_info, self.link_mode)
                for link in links:
                    pair_data = builder.pair(client_machine, 0, client_rank, server_rank, link,
                                             client_inventory, client_rank_info, server_rank_info,
                                             self._mapping_mode())
                    if pair_data:
                        pairs.append(pair_data)
            pairs.extend(errors)
        return pairs

    def _mapping_mode(self):
        from sprinkler.auto.bandwidth.topology.inventory import xboard_mapping_mode
        return xboard_mapping_mode(same_plane=self.same_plane, all2all=self.all2all)

    def selected_target_plan(self):
        if not self.remote_selected:
            raise ValueError(XBOARD_D2D_SOURCE_ERROR)

        context = self._target_context()
        connection_args = self._connector_args()
        manager = SSHOSConnector(args=connection_args, result_processor=ResultProcessor())
        collector = ClusterInventoryCollector(connection_args, manager)
        plans = []

        if self.local_selection:
            servers, clients = context.get_local_targets(), context.get_targets("cpu_os")
            for server in servers:
                key = (server.host, server.port)
                targets = [target for target in clients if (target.host, target.port) != key]
                client = manager.connect_client(server)
                try:
                    plans.append(collector.collect(client, server, targets))
                finally:
                    client.close()
        else:
            plans.append(collector.collect_command_host(context.get_targets("cpu_os")))

        pairs = [pair for plan in plans for pair in self.inventory_pairs(plan)]
        return None, ranks_from_pairs(pairs), pairs

    def inventory_pairs(self, remote_plan):
        local_inventory, target_inventories, errors = remote_inventory_parts(remote_plan)
        if not local_inventory or not target_inventories:
            if local_inventory and errors:
                return errors
            raise ValueError(XBOARD_D2D_SOURCE_ERROR)

        ranks = self.ranks(remote_plan=remote_plan)
        ranks = ranks or unique_ints(item.get("rank") for item in local_inventory.get("ranks") or [])
        builder = ClusterPairBuilder(local_inventory, target_inventories, edge_strict=False)
        pairs = builder.xboard_pairs(ranks, self.link_mode, self.same_plane, self.all2all)
        return [*pairs, *errors]

    def remote_pairs(self, remote_plan):
        raw_pairs = [dict(pair) for pair in remote_plan.get("eid_pairs") or [] if isinstance(pair, dict)]
        ranks = self.ranks(remote_plan=remote_plan, pairs=raw_pairs)
        rank_set = set(ranks)
        pairs = []
        for mode in self.mode_values:
            for pair in raw_pairs:
                if not pair_mode(pair, mode):
                    continue
                if ranks and not (set(pair_ranks(pair)) & rank_set):
                    continue
                if pair.get("kind") == "intra_d2h" and not pair.get("client_execute_eid"):
                    pair["client_execute_eid"] = pair.get("client_eid32", "")
                pairs.append(pair)

        if not pairs:
            raise ValueError(f"remote_plan has no {self.mode_label} eid_pairs matching request")
        return pairs

    def ranks(self, remote_plan=None, pairs=None, topology=None, host_pairs=None):
        if self.rank_spec:
            return parse_range(self.rank_spec)
        if remote_plan and remote_plan.get("ranks"):
            return unique_ints(remote_plan["ranks"])
        if pairs:
            return ranks_from_pairs(pairs)
        if topology is not None and topology.ranks():
            return topology.ranks()
        return sorted(int(rank) for rank in host_pairs or {})

    def load_remote_plan(self):
        path = str(getattr(self.args, "remote_plan", "") or "").strip()
        data = env_json_b64("SPRINKLER_REMOTE_PLAN_B64") or {}
        if not data and path:
            data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
        return data

def plan_eid_pairs(args, run_log=None):
    if isinstance(args, RunRequest):
        return EidPairPlanContext.from_request(args, run_log).plan()
    return EidPairPlanContext(args, run_log).plan()

def get_eid_pairs(args):
    run_log = RunLog(args, default_check_id="eid_pairs")
    run_log.info(f"log_dir={run_log.path}")
    try:
        ranks, pairs = _plan_and_format_eid_pairs(args, run_log)
        failed = _emit_eid_pairs_results(run_log, ranks, pairs)
        run_log.finish_log_dir()
        return 0 if failed == 0 else 1
    except Exception as exc:
        return run_log.fail_error("eid_pairs", exc)


PAIR_REQUEST_OPTIONS = (
    "mode", "rank", "same_plane", "pair_spec", "xboard_pair_spec",
    "link_mode", "d2d_mode", "d2d_main", "server_rank", "remote_plan",
)


def _request_from_args(args, feature):
    options = {name: getattr(args, name) for name in PAIR_REQUEST_OPTIONS
               if hasattr(args, name)}
    return request_from_args(args, feature, options=options)


def _plan_and_format_eid_pairs(args, run_log):
    plan_args = copy.copy(args)
    plan_args.d2d_mode = "alltoall"
    _, ranks, pairs = plan_eid_pairs(plan_args, run_log)
    pairs = deduplicate_d2d_pairs(pairs)
    pairs = sorted(pairs, key=lambda item: (
        str(item.get("kind") or ""), str(display_link(item.get("link"))),
        int_value(item.get("client_rank"), 0), int_value(item.get("server_rank"), 0)))
    return ranks, pairs


def _pair_request_options(request):
    options = dict(request.options)
    options["d2d_mode"] = "alltoall"
    if request.feature == "npu_ip":
        options["mode"] = "h2d"
    return options


def _format_eid_pairs(pairs):
    pairs = deduplicate_d2d_pairs(pairs)
    return sorted(pairs, key=lambda item: (
        str(item.get("kind") or ""), str(display_link(item.get("link"))),
        int_value(item.get("client_rank"), 0), int_value(item.get("server_rank"), 0)))


def _plan_and_format_eid_pairs_request(request, run_log, options=None):
    options = options if options is not None else _pair_request_options(request)
    _, ranks, pairs = EidPairPlanContext.from_request(
        request, run_log, options=options).plan()
    return ranks, _format_eid_pairs(pairs)


def _emit_eid_pairs_results(run_log, ranks, pairs):
    run_log.write_results(pairs)
    run_log.info(f"rank={','.join(str(rank) for rank in ranks)} pair_total={len(pairs)}")
    show_link = has_link_distinction(pairs)
    previous_header = ""
    for pair in pairs:
        level = "INFO" if run_log.formatter.result_ok(pair) or no_topo_mapping(pair) else "WARN"
        header = preview_header(pair, show_link)
        if header != previous_header:
            run_log.log("INFO", header)
            previous_header = header
        run_log.log(level, preview_line(pair))
    runnable_pairs, skipped = partition_executable_pairs(pairs)
    failed = sum(1 for pair in runnable_pairs if not run_log.formatter.result_ok(pair))
    runnable = len(runnable_pairs)
    run_log.info(f"skipped_no_topo_mapping={skipped}")
    run_log.auto_details("eid_pairs", runnable - failed, runnable)
    return failed


def _failed_pair_count(pairs, run_log):
    runnable_pairs, _ = partition_executable_pairs(pairs)
    if run_log is not None:
        return sum(1 for pair in runnable_pairs if not run_log.formatter.result_ok(pair))
    return sum(1 for pair in runnable_pairs if not pair.get("ok", True))


def _run_eid_pairs_remote_control(request, run_log, options):
    def plan_one(target):
        target_errors = []
        try:
            snapshot = collect_target_snapshot(target, request)
            _, ranks, pairs = EidPairPlanContext.from_snapshot(
                snapshot, options, run_log=run_log).plan()
            pairs = _format_eid_pairs(pairs)
        except Exception as exc:
            ranks, pairs = [], []
            target_errors.append(str(exc))
        failed = _failed_pair_count(pairs, run_log) if pairs else 0
        ok = not target_errors and failed == 0
        summary = {
            "target": target.label(), "host": target.host, "port": target.port,
            "ok": ok, "pair_total": len(pairs), "failed": failed,
            "ranks": list(ranks), "errors": list(target_errors),
        }
        return summary, ranks, pairs, target_errors

    targets = list(request.targets)
    outcomes = run_parallel(targets, plan_one, workers=request.parallel, label="eid-pairs")
    target_results = [summary for summary, _, _, _ in outcomes]
    all_ranks = [rank for _, ranks, _, _ in outcomes for rank in ranks]
    all_pairs = [pair for _, _, pairs, _ in outcomes for pair in pairs]
    errors = [f"{summary['host']}: {error}"
              for summary, _, _, target_errors in outcomes for error in target_errors]
    ranks = unique_ints(all_ranks)
    if run_log is not None:
        _emit_eid_pairs_results(run_log, ranks, all_pairs)
    errors.extend(preview_line(pair) for pair in all_pairs if not pair.get("ok", True))
    ok = bool(target_results) and all(item["ok"] for item in target_results)
    return RunResult(
        feature=request.feature, ok=ok,
        data={"ranks": ranks, "pairs": all_pairs, "target_results": target_results},
        errors=errors,
    )


def _run_eid_pairs_request(request, run_log=None):
    try:
        options = _pair_request_options(request)
        if "uboe-xboard" in mode_list(str(options.get("mode") or "")):
            return RunResult(
                feature=request.feature, ok=False,
                errors=["-mode uboe-xboard 已迁移到 -cluster-bw，当前暂不支持"])
        if any(not target.is_local for target in request.targets):
            return _run_eid_pairs_remote_control(request, run_log, options)
        ranks, pairs = _plan_and_format_eid_pairs_request(
            request, run_log, options=options)
    except Exception as exc:
        return RunResult(feature=request.feature, ok=False, errors=[str(exc)])
    failed = 0
    if run_log is not None:
        failed = _emit_eid_pairs_results(run_log, ranks, pairs)
    else:
        failed = _failed_pair_count(pairs, run_log)
    errors = [
        preview_line(pair) for pair in pairs if not pair.get("ok", True)
    ] if failed else []
    return RunResult(
        feature=request.feature, ok=failed == 0,
        data={"ranks": ranks, "pairs": pairs}, errors=errors,
    )


@register_feature(
    "npu_ip", target_type="cpu_os", supports_local=True,
    option_names=PAIR_REQUEST_OPTIONS, connection_type="ssh_os")
@register_feature(
    "pairs", target_type="cpu_os", supports_local=True,
    option_names=PAIR_REQUEST_OPTIONS, connection_type="ssh_os")
def _eid_pairs_request_entry(request, run_log=None):
    return _run_eid_pairs_request(request, run_log=run_log)


def _eid_pairs_execute(args, feature):
    run_log = RunLog(args, default_check_id="eid_pairs")
    run_log.info(f"log_dir={run_log.path}")
    try:
        request = _request_from_args(args, feature)
        result = run_feature(request, run_log=run_log)
    except Exception as exc:
        return run_log.fail_error("eid_pairs", exc)
    if not result.ok and result.errors and not result.data:
        return run_log.fail_error("eid_pairs", RuntimeError("; ".join(result.errors)))
    for error in result.errors:
        run_log.fail(str(error))
    run_log.finish_log_dir()
    return 0 if result.ok else 1


def npu_ip_execute(args):
    return _eid_pairs_execute(args, "npu_ip")


def pairs_execute(args):
    return _eid_pairs_execute(args, "pairs")
