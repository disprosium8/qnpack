"""Local native STAB construction for resolved DQC inventory entries."""

import netsquid as ns
from netsquid.components.qprocessor import QuantumProcessor

from qnpack.ft.execution import native
from qnpack.ft.hardware import PhysicalProfile

from .inventory import QpuInventoryEntry


def _local_profile(entry: QpuInventoryEntry) -> PhysicalProfile:
    if ns.get_qstate_formalism() != ns.QFormalism.STAB:
        raise ValueError(f"{entry.node_id}: runner must select NetSquid STAB")
    return entry.profile.as_ft_profile()


def make_stab_processor(name: str, entry: QpuInventoryEntry) -> QuantumProcessor:
    """Build one processor with a memory position for each topology role."""
    return native.make_processor(name, len(entry.positions), _local_profile(entry))


def validate_stab_processor(processor: QuantumProcessor, entry: QpuInventoryEntry) -> None:
    """Check a constructed processor against the topology and local STAB profile."""
    native.validate_processor(processor, len(entry.positions), _local_profile(entry), entry.node_id)
