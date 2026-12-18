"""Join hardware profiles to the QPU IDs and memory positions used by DQC."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from qnpack.ft.execution import QpuSpec

from .catalog import HardwareProfile, HardwareProfileCatalog


_ROLES = ("data", "communication")


def _positions(node: Mapping) -> tuple[str, ...]:
    """Translate the topology's one-based qubit IDs to processor indices."""
    path = f"QNode {node['id']!r}.qubitSettings.qubits"
    settings = node.get("qubitSettings")
    qubits = settings.get("qubits") if isinstance(settings, Mapping) else None
    if not isinstance(qubits, list) or not qubits:
        raise ValueError(f"{path} must be a nonempty list")

    roles = [""] * len(qubits)
    for index, qubit in enumerate(qubits):
        if not isinstance(qubit, Mapping):
            raise ValueError(f"{path}[{index}] must be a mapping")
        raw_id = qubit.get("ID")
        qubit_id = raw_id
        if isinstance(raw_id, str) and raw_id.isascii() and raw_id.isdecimal():
            qubit_id = int(raw_id)
        if type(qubit_id) is not int or not 1 <= qubit_id <= len(roles):
            raise ValueError(f"{path}[{index}].ID must be in 1..{len(roles)}, got {raw_id!r}")
        if roles[qubit_id - 1]:
            raise ValueError(f"{path}[{index}].ID duplicates qubit {qubit_id}")
        role = qubit.get("type")
        if role not in _ROLES:
            raise ValueError(f"{path}[{index}].type must be 'data' or 'communication', got {role!r}")
        roles[qubit_id - 1] = role
    return tuple(roles)


@dataclass(frozen=True, slots=True)
class QpuInventoryEntry:
    """One QNode. Each positions[i] is the role at physical memory position i."""

    node_id: str
    qpu_id: int
    profile: HardwareProfile
    assignment_source: Literal["default", "explicit", "legacy"]
    positions: tuple[str, ...]

    def __post_init__(self):
        if not isinstance(self.node_id, str) or not self.node_id.strip():
            raise ValueError("Missing topology node ID")
        if type(self.qpu_id) is not int or self.qpu_id < 1:
            raise ValueError("Expected a positive QPU ID")
        if not isinstance(self.profile, HardwareProfile):
            raise TypeError("Expected a resolved hardware profile")
        if self.assignment_source not in ("default", "explicit", "legacy"):
            raise ValueError("Invalid profile assignment source")
        if (not isinstance(self.positions, tuple) or not self.positions
                or any(role not in _ROLES for role in self.positions)):
            raise ValueError("Expected a nonempty tuple of physical position roles")

    @property
    def profile_name(self) -> str:
        return self.profile.name

    @property
    def profile_hash(self) -> str:
        return self.profile.profile_hash

    def as_qpu_spec(self) -> QpuSpec:
        """Describe the local FT processor without opening a state session."""
        return QpuSpec(self.qpu_id, len(self.positions), self.profile.as_ft_profile())


@dataclass(frozen=True, slots=True)
class HardwareInventory:
    """Resolved QNodes, ordered by one-based DQC QPU ID."""

    nodes: tuple[QpuInventoryEntry, ...]

    def __post_init__(self):
        if not isinstance(self.nodes, tuple) or not self.nodes:
            raise ValueError("Expected a nonempty tuple of QNodes")
        previous = ""
        for qpu_id, node in enumerate(self.nodes, start=1):
            if not isinstance(node, QpuInventoryEntry):
                raise TypeError("Expected a QPU inventory entry")
            if node.qpu_id != qpu_id or node.node_id <= previous:
                raise ValueError("QNodes must be unique and numbered from 1 in topology ID order")
            previous = node.node_id

    @classmethod
    def from_topology(cls, catalog: HardwareProfileCatalog, topology_data: list) -> "HardwareInventory":
        """Resolve a DQC topology before constructing any mutable hardware."""
        if (not isinstance(topology_data, list) or len(topology_data) != 1
                or not isinstance(topology_data[0], Mapping)):
            raise ValueError("Expected a list containing one DQC topology mapping")
        nodes = topology_data[0].get("nodes")
        if not isinstance(nodes, list):
            raise ValueError("topology.nodes must be a list")

        seen = set()
        qnodes = {}
        for index, node in enumerate(nodes):
            path = f"topology.nodes[{index}]"
            if not isinstance(node, Mapping):
                raise ValueError(f"{path} must be a mapping")
            node_id = node.get("id")
            if not isinstance(node_id, str) or not node_id.strip():
                raise ValueError(f"{path}.id must be a nonempty string")
            if node_id in seen:
                raise ValueError(f"{path}.id duplicates topology node {node_id!r}")
            seen.add(node_id)
            settings = node.get("systemSettings")
            kind = settings.get("type") if isinstance(settings, Mapping) else None
            if not isinstance(kind, str) or not kind.strip():
                raise ValueError(f"{path}.systemSettings.type missing for node {node_id!r}")
            if kind == "QNode":
                qnodes[node_id] = node

        for node_id, name in catalog.assignments.items():
            if node_id not in qnodes:
                reason = "not a QNode" if node_id in seen else "unknown topology node"
                raise ValueError(f"hardware.assignments.{node_id} ({name!r}): {reason}")
        if not qnodes:
            raise ValueError("topology.nodes must include at least one QNode")

        # QPUNodeBuilder.create_nodes_from_topology numbers only QNodes, by ID.
        entries = []
        for qpu_id, node_id in enumerate(sorted(qnodes), start=1):
            profile = catalog.resolve(node_id)
            source = "explicit" if node_id in catalog.assignments else "default"
            entries.append(QpuInventoryEntry(
                node_id, qpu_id, profile, "legacy" if catalog.legacy else source,
                _positions(qnodes[node_id]),
            ))
        return cls(tuple(entries))

    def profile(self, qpu_id: int) -> HardwareProfile:
        if type(qpu_id) is not int or not 1 <= qpu_id <= len(self.nodes):
            raise ValueError(f"Unknown QPU ID {qpu_id!r}")
        return self.nodes[qpu_id - 1].profile
