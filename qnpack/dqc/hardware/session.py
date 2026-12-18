"""Borrow DQC-owned processors for local encoded programs on the runner's clock."""

from collections.abc import Callable

import netsquid as ns

from qnpack.ft.execution import PositionBinding, QpuExecutionService, StateSessionSpec
from qnpack.ft.execution.netsquid_stab import NetSquidStabBackend

from .inventory import HardwareInventory


def open_stab_service(net, *, run_id: str, session_id: str,
                      is_live: Callable[[PositionBinding], bool]) -> QpuExecutionService:
    """Open one local STAB session across a constructed network's QPUs.

    The caller supplies the current lease/epoch check and drives NetSquid.
    Only data positions are eligible here. Communication slots remain reserved
    for future transport support. Do not run physical or factory dispatchers
    on this network while the service is open.
    """
    inventory = getattr(net, "hardware_inventory", None)
    if not isinstance(inventory, HardwareInventory):
        raise ValueError("Expected a DQC network built with named STAB hardware")
    if not callable(is_live):
        raise TypeError("A live position lease check is required")
    processors = {}
    for entry in inventory.nodes:
        name = f"QPU_{entry.qpu_id}"
        node = net.nodes.get(name)
        if node is None or node.qmemory is None or node.qmemory is not node.subcomponents.get("QPU"):
            raise ValueError(f"{entry.node_id}: missing network processor for {name}")
        processors[entry.qpu_id] = node.qmemory

    def leased_data(binding):
        entry = inventory.nodes[binding.qpu_id - 1]
        return entry.positions[binding.position] == "data" and is_live(binding)

    spec = StateSessionSpec(run_id, session_id, tuple(entry.as_qpu_spec() for entry in inventory.nodes))
    backend = NetSquidStabBackend(borrowed_processors=processors)
    return QpuExecutionService(backend, spec, is_live=leased_data, now_ns=ns.sim_time)
