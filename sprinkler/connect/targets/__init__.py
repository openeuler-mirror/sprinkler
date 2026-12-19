"""Connection target resolution from args/xlsx; this module does not execute SSH."""

from sprinkler.connect.targets._base import (
    CabinetRef,
    ConnectionTarget,
    LOCAL_TARGET_SOURCE,
    NodeRef,
    _build_meta,
    _build_node_ref,
)
from sprinkler.connect.targets._builder import TargetBuilder
from sprinkler.connect.targets._context import (
    TargetContext,
    has_remote_target_selection,
    local_target,
)
from sprinkler.connect.targets._ip_spec import NodeIpSpec
from sprinkler.connect.targets._selector import TargetSelector

__all__ = [
    "CabinetRef",
    "ConnectionTarget",
    "LOCAL_TARGET_SOURCE",
    "NodeIpSpec",
    "NodeRef",
    "TargetBuilder",
    "TargetContext",
    "TargetSelector",
    "has_remote_target_selection",
    "local_target",
]
