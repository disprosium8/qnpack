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
