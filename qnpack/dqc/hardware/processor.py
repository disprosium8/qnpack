"""Local native STAB construction for resolved DQC inventory entries."""

import netsquid as ns
from netsquid.components.models.qerrormodels import T1T2NoiseModel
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


def _channel(model):
    # Equal numeric rates can describe different Pauli distributions.
    return None if model is None else (type(model), dict(model.properties))


def noise_model_ids(processor: QuantumProcessor) -> set[int]:
    """A processor may share noise models within its own gate table and memory."""
    models = [gate.quantum_noise_model for gate in processor.get_physical_instructions()]
    models.extend(pos.models["noise_model"] for pos in processor.mem_positions)
    return {id(model) for model in models if model is not None}


def validate_stab_processor(processor: QuantumProcessor, entry: QpuInventoryEntry) -> None:
    """Check the installed local model without submitting work or touching qubits.

    Schema 1 uses unrestricted local gates and one memory profile across roles.
    Emission and transport are outside this local instruction set.
    """
    profile = _local_profile(entry)
    if not isinstance(processor, QuantumProcessor):
        raise TypeError(f"{entry.node_id}: expected a NetSquid QuantumProcessor")
    if processor.num_positions != len(entry.positions):
        raise ValueError(f"{entry.node_id}: processor capacity differs from topology")
    for key in ("qin_noise_model", "qout_noise_model"):
        if processor.models[key] is not None:
            raise ValueError(f"{entry.node_id}: unexpected processor channel {key}")
    if processor.fallback_to_nonphysical or processor.get_composite_instructions():
        raise ValueError(f"{entry.node_id}: unexpected fallback or composite instructions")

    expected = {p.instruction: p for p in native.physical_instructions(profile)}
    for actual in processor.get_physical_instructions():
        gate = actual.instruction
        reference = expected.pop(gate, None)
        if reference is None or actual.topology is not None or actual.instr_params:
            raise ValueError(f"{entry.node_id}: unsupported instruction or topology for {gate.name}")
        if actual.duration != reference.duration or actual.parallel != reference.parallel:
            raise ValueError(f"{entry.node_id}: incompatible duration or parallelism for {gate.name}")
        if (actual.apply_q_noise_after != reference.apply_q_noise_after
                or actual.classical_noise_model is not None
                or _channel(actual.quantum_noise_model) != _channel(reference.quantum_noise_model)):
            raise ValueError(f"{entry.node_id}: incompatible noise channel or order for {gate.name}")
    if expected:
        missing = sorted(gate.name for gate in expected)
        raise ValueError(f"{entry.node_id}: missing physical instructions {missing}")

    memory = None
    if profile.t1_ns:
        memory = (T1T2NoiseModel, {"T1": profile.t1_ns, "T2": profile.t2_ns})
    for index, position in enumerate(processor.mem_positions):
        if _channel(position.models["noise_model"]) != memory:
            raise ValueError(f"{entry.node_id}: incompatible memory model at position {index}")
