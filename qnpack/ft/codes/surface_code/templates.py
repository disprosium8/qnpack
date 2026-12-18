"""Pure surface-code instruction templates in legacy submission order.

Layers group disjoint instructions. A boundary between layers does not impose
a timing barrier. In particular, the two instructions of an X-basis preparation
or readout stay adjacent for each qubit in the flattened program.
"""

from collections.abc import Iterable, Iterator, Sequence

from qnpack.ft.execution import Instruction, ProgramTemplate

from .distributed import DistributedSurgeryLayout
from .geometry import Stabilizer, SurfaceCodeLayout
from .schedule import partition_conflict_free
from .surgery import AncillaCorridorLayout

_Layer = tuple[Instruction, ...]


def _measurements(keyed_positions: Iterable[tuple[int, str]], basis: str) -> Iterator[_Layer]:
    if basis == "X":
        for q, key in keyed_positions:
            yield (Instruction("h", (q,)),)
            yield (Instruction("measure", (q,), key),)
    elif basis == "Z":
        layer = tuple(Instruction("measure", (q,), key) for q, key in keyed_positions)
        if layer:
            yield layer
    else:
        raise ValueError(f"basis must be 'X' or 'Z', got {basis!r}")


def _cnot_layers(
    checks: Sequence[Stabilizer], ancilla_controls: bool, pad_data: set[int],
) -> Iterator[_Layer]:
    for step in range(max((s.weight for s in checks), default=0)):
        pairs = []
        for s in checks:
            if step < s.weight:
                anc, data = s.ancilla_index, s.data_qubits[step]
                pairs.append((anc, data) if ancilla_controls else (data, anc))
        for layer in partition_conflict_free(pairs):
            gates = [Instruction("cnot", pair) for pair in layer]
            if pad_data:
                active = {q for pair in layer for q in pair}
                gates.extend(Instruction("idle", (q,)) for q in sorted(pad_data - active))
            yield tuple(gates)


def _syndrome_layers(
    local: Sequence[Stabilizer], seam: Sequence[Stabilizer], pad_data: set[int],
) -> Iterator[_Layer]:
    for basis in ("X", "Z"):
        checks = [s for s in local if s.stab_type == basis]
        if basis == "X":
            for s in checks:
                yield (Instruction("init", (s.ancilla_index,)),)
                yield (Instruction("h", (s.ancilla_index,)),)
        elif checks:
            yield tuple(Instruction("init", (s.ancilla_index,)) for s in checks)

        # Seam ancillas already hold Bell halves. They join the same first-fit
        # substeps as local checks, but must never be reset or prepared here.
        checks.extend(s for s in seam if s.stab_type == basis)
        yield from _cnot_layers(checks, basis == "X", pad_data)
        yield from _measurements(((s.ancilla_index, s.name) for s in checks), basis)


def patch_round(layout: SurfaceCodeLayout, *, idle_padding: bool = False) -> ProgramTemplate:
    """Extract one isolated patch's X checks followed by its Z checks."""
    pad = set(range(layout.num_data_qubits)) if idle_padding else set()
    return ProgramTemplate(
        f"patch/d{layout.distance}", layout.total_qubits,
        tuple(_syndrome_layers(layout.all_stabilizers, (), pad)),
        idle_padding=idle_padding,
    )


def corridor_round(
    layout: AncillaCorridorLayout, phase: str, *, idle_padding: bool = False,
) -> ProgramTemplate:
    """Extract all local checks for an idle, ZZ-merge or XX-merge round."""
    pad = set(range(layout.num_data_qubits)) if idle_padding else set()
    return ProgramTemplate(
        f"corridor/d{layout.distance}/gap{layout.gap}/{phase}", layout.total_qubits,
        tuple(_syndrome_layers(layout.active_stabilizers(phase), (), pad)),
        idle_padding=idle_padding,
    )


def node_round(
    layout: DistributedSurgeryLayout, node: str, phase: str, *,
    idle_padding: bool = False, include_seam: bool = True,
) -> ProgramTemplate:
    """Extract one node's local checks and optionally its half of seam checks."""
    if node == "a":
        size = layout.num_qubits_a
        local = layout.active_local_stabilizers_a(phase)
    elif node == "b":
        size = layout.num_qubits_b
        local = layout.active_local_stabilizers_b(phase)
    else:
        raise ValueError(f"node must be 'a' or 'b', got {node!r}")

    seam = []
    if include_seam:
        for s in layout.seam_stabilizers_for_phase(phase):
            comm, data = (s.comm_pos_a, s.data_a) if node == "a" else (s.comm_pos_b, s.data_b)
            seam.append(Stabilizer(s.name, s.stab_type, comm, data, s.coord))
    pad = set(layout.active_data_positions(node, phase)) if idle_padding else set()
    scope = "full" if include_seam else "local"
    return ProgramTemplate(
        f"node/d{layout.distance}/{layout.seam_mode}/{node}/{phase}/{scope}", size,
        tuple(_syndrome_layers(local, seam, pad)), idle_padding=idle_padding,
        requires_bell_pairs=bool(seam),
    )


def initialize(num_positions: int, positions: Iterable[int] | None = None) -> ProgramTemplate:
    """Reset the selected positions, defaulting to the entire register."""
    if positions is None:
        positions = range(num_positions)
    layer = tuple(Instruction("init", (q,)) for q in positions)
    return ProgramTemplate("initialize", num_positions, (layer,))


def prepare_plus(num_positions: int, positions: Iterable[int]) -> ProgramTemplate:
    """Apply H to the selected, previously initialized data positions."""
    layer = tuple(Instruction("h", (q,)) for q in positions)
    return ProgramTemplate("prepare_plus", num_positions, (layer,))


def logical_pauli(num_positions: int, support: Iterable[int], pauli: str) -> ProgramTemplate:
    """Apply a logical X or Z on the corresponding layout-provided support."""
    if pauli not in ("X", "Z"):
        raise ValueError(f"pauli must be 'X' or 'Z', got {pauli!r}")
    layer = tuple(Instruction(pauli.lower(), (q,)) for q in support)
    return ProgramTemplate(f"logical_pauli/{pauli}", num_positions, (layer,))


def measure_data(
    num_positions: int, positions: Iterable[int], basis: str = "Z", *, key_prefix: str = "d",
) -> ProgramTemplate:
    """Use local indices in output keys, e.g. d0, target_d0 or zz_gap0."""
    keyed = ((q, f"{key_prefix}{i}") for i, q in enumerate(positions))
    return ProgramTemplate(f"measure_data/{basis}", num_positions, tuple(_measurements(keyed, basis)))
