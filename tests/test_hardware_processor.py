"""V40/V41 standalone STAB processor construction and injected-model checks."""

from dataclasses import replace
from pathlib import Path

import netsquid as ns
from netsquid.components import instructions as gates
from netsquid.components.models.cerrormodels import ClassicalErrorModel
from netsquid.components.models.qerrormodels import DepolarNoiseModel, T1T2NoiseModel
from netsquid.components.qprocessor import PhysicalInstruction, QuantumProcessor
import pytest

from qnpack.dqc.hardware import load_hardware
from qnpack.dqc.hardware.processor import make_stab_processor, validate_stab_processor
from qnpack.ft.execution import native
from qnpack.ft.execution.noise_models import SingleQubitDepolarNoiseModel


TESTS = Path(__file__).resolve().parent


@pytest.fixture
def entry():
    point = load_hardware(TESTS / "configs/hardware_profiles.yml",
                          base_dir=TESTS.parent / "qnpack" / "dqc")
    return point.inventory.nodes[1]


@pytest.fixture(autouse=True)
def stab():
    previous = ns.get_qstate_formalism()
    state = ns.get_random_state().get_state()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    yield
    ns.sim_reset()
    ns.set_qstate_formalism(previous)
    ns.get_random_state().set_state(state)


def _gate(processor, instruction):
    gate, = processor.get_physical_instructions(instruction=instruction)
    return gate


def test_standalone_uses_inventory_and_validates_without_second_processor(entry, monkeypatch):
    processor = make_stab_processor("standalone", entry)
    assert processor.name == "standalone"
    assert processor.num_positions == len(entry.positions) == 40
    assert _gate(processor, gates.INSTR_CNOT).duration == 5350
    assert _gate(processor, gates.INSTR_H).duration == 2500
    assert processor.mem_positions[0].models["noise_model"].properties["T2"] == 150000
    spectator, = ns.qubits.create_qubits(1)
    processor.put(spectator, positions=[39])
    ns.sim_run(duration=100)
    monkeypatch.setattr(native, "make_processor", lambda *a, **kw: pytest.fail("second processor"))
    validate_stab_processor(processor, entry)
    assert ns.sim_time() == 100
    assert processor.delta_time([39]) == [100]
    assert processor.peek(39, skip_noise=True)[0] is spectator


def test_requires_stab_without_changing_formalism(entry):
    processor = make_stab_processor("node", entry)
    ns.set_qstate_formalism(ns.QFormalism.KET)
    with pytest.raises(ValueError, match="STAB"):
        make_stab_processor("other", entry)
    with pytest.raises(ValueError, match="STAB"):
        validate_stab_processor(processor, entry)
    assert ns.get_qstate_formalism() == ns.QFormalism.KET


@pytest.mark.parametrize("gate, field, value, reason", [
    (gates.INSTR_INIT, "apply_q_noise_after", False, "noise"),
    (gates.INSTR_MEASURE, "apply_q_noise_after", True, "noise"),
    (gates.INSTR_CNOT, "parallel", False, "parallelism"),
    (gates.INSTR_H, "duration", 2501., "duration"),
    (gates.INSTR_X, "quantum_noise_model", None, "noise"),
    (gates.INSTR_MEASURE, "classical_noise_model", ClassicalErrorModel(), "noise"),
    (gates.INSTR_MEASURE, "instr_params", {"inplace": False}, "instruction"),
])
def test_reject_mutated_instruction(entry, gate, field, value, reason):
    processor = make_stab_processor("node", entry)
    setattr(_gate(processor, gate), field, value)
    with pytest.raises(ValueError, match=reason):
        validate_stab_processor(processor, entry)


@pytest.mark.parametrize("channel", ["independent", "mixture", "rate"])
def test_equal_duration_wrong_cnot_channel(entry, channel):
    processor = make_stab_processor("node", entry)
    cnot = _gate(processor, gates.INSTR_CNOT)
    rate = entry.profile.two_q_error
    if channel == "independent":
        cnot.quantum_noise_model = SingleQubitDepolarNoiseModel(rate)
    elif channel == "mixture":
        cnot.quantum_noise_model = DepolarNoiseModel(rate, time_independent=True)
    else:
        cnot.quantum_noise_model.properties["depolar_prob"] = 2 * rate
    with pytest.raises(ValueError, match="noise"):
        validate_stab_processor(processor, entry)


@pytest.mark.parametrize("position", [0, 39])
def test_reject_memory_mismatch_on_either_role(entry, position):
    processor = make_stab_processor("node", entry)
    processor.mem_positions[position].models["noise_model"] = T1T2NoiseModel(
        T1=entry.profile.t1_ns, T2=entry.profile.t2_ns - 1,
    )
    with pytest.raises(ValueError, match=f"memory model at position {position}"):
        validate_stab_processor(processor, entry)


def test_disabled_memory_does_not_accept_silent_replacement(entry):
    entry = replace(entry, profile=replace(entry.profile, t1_ns=0, t2_ns=0))
    processor = make_stab_processor("node", entry)
    validate_stab_processor(processor, entry)
    processor.mem_positions[0].models["noise_model"] = T1T2NoiseModel(T1=1e15, T2=1e15)
    with pytest.raises(ValueError, match="memory"):
        validate_stab_processor(processor, entry)


@pytest.mark.parametrize("defect", ["missing", "extra", "restricted", "fallback", "composite"])
def test_reject_incompatible_instruction_support(entry, defect):
    if defect == "missing":
        instructions = native.physical_instructions(entry.profile.as_ft_profile())
        processor = QuantumProcessor("node", num_positions=len(entry.positions),
                                     phys_instructions=instructions[:-1])
    else:
        processor = make_stab_processor("node", entry)
        if defect == "extra":
            processor.add_physical_instruction(PhysicalInstruction(gates.INSTR_S, duration=2500))
        elif defect == "restricted":
            processor.add_physical_instruction(
                PhysicalInstruction(gates.INSTR_X, duration=2500, parallel=True, topology=[0]))
        elif defect == "fallback":
            processor.fallback_to_nonphysical = True
        else:
            processor.add_composite_instruction(gates.INSTR_Y, [(gates.INSTR_X, 0), (gates.INSTR_Z, 0)])
    with pytest.raises(ValueError, match="instruction"):
        validate_stab_processor(processor, entry)


def test_reject_wrong_capacity(entry):
    processor = make_stab_processor("node", entry)
    with pytest.raises(ValueError, match="capacity"):
        validate_stab_processor(processor, replace(entry, positions=entry.positions[:-1]))


@pytest.mark.parametrize("channel", ["qin_noise_model", "qout_noise_model"])
def test_undeclared_processor_channel_cannot_change_local_operations(entry, channel):
    from qnpack.ft.execution.noise_models import BitFlipNoiseModel

    processor = make_stab_processor("node", entry)
    processor.models[channel] = BitFlipNoiseModel(1)
    with pytest.raises(ValueError, match=channel):
        validate_stab_processor(processor, entry)
