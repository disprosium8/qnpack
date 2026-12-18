"""Translate FT physical profiles and programs to native NetSquid objects."""

from netsquid.components.instructions import (
    INSTR_CNOT, INSTR_H, INSTR_I, INSTR_INIT, INSTR_MEASURE, INSTR_X, INSTR_Z,
)
from netsquid.components.models.qerrormodels import T1T2NoiseModel
from netsquid.components.qprocessor import PhysicalInstruction, QuantumProcessor
from netsquid.components.qprogram import QuantumProgram

from qnpack.ft.hardware import PhysicalProfile
from .noise_models import (
    BitFlipNoiseModel, SingleQubitDepolarNoiseModel, TwoQubitDepolarNoiseModel,
)
from .program import ProgramTemplate, instruction_durations


_INSTRUCTIONS = {
    "init": INSTR_INIT,
    "h": INSTR_H,
    "cnot": INSTR_CNOT,
    "measure": INSTR_MEASURE,
    "x": INSTR_X,
    "z": INSTR_Z,
    "idle": INSTR_I,
}


def physical_instructions(profile: PhysicalProfile) -> list[PhysicalInstruction]:
    """Return fresh local instructions and noise models for this profile."""
    durations = instruction_durations(profile)
    single = SingleQubitDepolarNoiseModel(profile.p_1q) if profile.p_1q else None
    models = {
        "init": BitFlipNoiseModel(profile.p_reset) if profile.p_reset else None,
        "h": single,
        "cnot": TwoQubitDepolarNoiseModel(profile.p_2q) if profile.p_2q else None,
        "measure": BitFlipNoiseModel(profile.p_meas) if profile.p_meas else None,
        "x": single,
        "z": single,
        "idle": SingleQubitDepolarNoiseModel(profile.p_idle) if profile.p_idle else None,
    }
    return [
        PhysicalInstruction(
            instruction, duration=durations[opcode], parallel=True,
            quantum_noise_model=models[opcode], apply_q_noise_after=opcode != "measure",
        )
        for opcode, instruction in _INSTRUCTIONS.items()
    ]


def make_processor(name: str, num_positions: int, profile: PhysicalProfile) -> QuantumProcessor:
    """Build a timed processor. NetSquid owns memory noise between instructions."""
    instructions = physical_instructions(profile)
    memory = None
    if profile.t1_ns and profile.t2_ns:
        memory = [T1T2NoiseModel(T1=profile.t1_ns, T2=profile.t2_ns)] * num_positions
    return QuantumProcessor(
        name, num_positions=num_positions, phys_instructions=instructions,
        mem_noise_models=memory, fallback_to_nonphysical=False,
    )


def _channel(model):
    # Equal numeric rates can describe different Pauli distributions.
    return None if model is None else (type(model), dict(model.properties))


def noise_model_ids(processor: QuantumProcessor) -> set[int]:
    """A processor may share noise models within its own gate table and memory."""
    models = [gate.quantum_noise_model for gate in processor.get_physical_instructions()]
    models.extend(pos.models["noise_model"] for pos in processor.mem_positions)
    return {id(model) for model in models if model is not None}


def validate_processor(processor: QuantumProcessor, num_positions: int,
                       profile: PhysicalProfile, label: str) -> None:
    """Check the installed local model without submitting work or touching qubits.

    Schema 1 uses unrestricted local gates and one memory profile across roles.
    Emission and transport are outside this local instruction set.
    """
    if not isinstance(processor, QuantumProcessor):
        raise TypeError(f"{label}: expected a NetSquid QuantumProcessor")
    if processor.num_positions != num_positions:
        raise ValueError(f"{label}: processor capacity differs from topology")
    for key in ("qin_noise_model", "qout_noise_model"):
        if processor.models[key] is not None:
            raise ValueError(f"{label}: unexpected processor channel {key}")
    if processor.fallback_to_nonphysical or processor.get_composite_instructions():
        raise ValueError(f"{label}: unexpected fallback or composite instructions")

    expected = {p.instruction: p for p in physical_instructions(profile)}
    for actual in processor.get_physical_instructions():
        gate = actual.instruction
        reference = expected.pop(gate, None)
        if reference is None or actual.topology is not None or actual.instr_params:
            raise ValueError(f"{label}: unsupported instruction or topology for {gate.name}")
        if actual.duration != reference.duration or actual.parallel != reference.parallel:
            raise ValueError(f"{label}: incompatible duration or parallelism for {gate.name}")
        if (actual.apply_q_noise_after != reference.apply_q_noise_after
                or actual.classical_noise_model is not None
                or _channel(actual.quantum_noise_model) != _channel(reference.quantum_noise_model)):
            raise ValueError(f"{label}: incompatible noise channel or order for {gate.name}")
    if expected:
        missing = sorted(gate.name for gate in expected)
        raise ValueError(f"{label}: missing physical instructions {missing}")

    memory = None
    if profile.t1_ns:
        memory = (T1T2NoiseModel, {"T1": profile.t1_ns, "T2": profile.t2_ns})
    for index, position in enumerate(processor.mem_positions):
        if _channel(position.models["noise_model"]) != memory:
            raise ValueError(f"{label}: incompatible memory model at position {index}")


def make_program(template: ProgramTemplate) -> QuantumProgram:
    """Emit one parallel batch in template order, leaving placement to dispatch."""
    return _emit_program(template, physical=True)


def _emit_program(template: ProgramTemplate, *, physical: bool) -> QuantumProgram:
    program = QuantumProgram(num_qubits=template.num_positions, parallel=True)
    for op in template.instructions:
        # Zero-duration physical gates in a parallel NetSquid batch can lose
        # measurements. The legacy untimed trial uses ideal instructions.
        program.apply(_INSTRUCTIONS[op.opcode], list(op.operands),
                      output_key=op.output_key or "last", physical=physical)
    return program
