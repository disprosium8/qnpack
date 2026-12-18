"""P1.5.0 hardware baselines for physical DQC and the native FT processor."""

from pathlib import Path
import random

import netsquid as ns
from netsquid.components import instructions as gates
from netsquid.components.models.qerrormodels import DepolarNoiseModel, T1T2NoiseModel
from netsquid.qubits import qubitapi as qapi
import numpy as np
import pytest

from qnpack.common.config import Config
from qnpack.dqc.models.node_builder import CustomEmissionNoiseModel, QPUNodeBuilder
from qnpack.dqc.network.topology import create_qpu_nodes, load_topology
from qnpack.dqc.protocols.qpu import DQC_EMIT
from qnpack.ft.codes.surface_code import SurfaceCodeLayout
from qnpack.ft.codes.surface_code.templates import initialize, patch_round
from qnpack.ft.execution import (
    PositionBinding, ProgramRequest, QpuExecutionService, QpuSpec, StateSessionSpec,
    netsquid_stab,
)
from qnpack.ft.execution.native import make_processor, make_program
from qnpack.ft.execution.noise_models import (
    BitFlipNoiseModel, SingleQubitDepolarNoiseModel, TwoQubitDepolarNoiseModel,
)
from qnpack.ft.hardware import PhysicalProfile


DQC_DIR = Path(__file__).resolve().parents[1] / "qnpack" / "dqc"


@pytest.fixture(autouse=True)
def isolate_simulation():
    previous = ns.get_qstate_formalism()
    rng = ns.get_random_state().get_state()
    emission_rng = random.getstate()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    ns.set_random_state(seed=731)
    yield
    ns.sim_reset()
    ns.set_qstate_formalism(previous)
    ns.get_random_state().set_state(rng)
    random.setstate(emission_rng)


@pytest.fixture
def config():
    return Config(str(DQC_DIR / "parameters.yml"))


def _node_a(config):
    topology = load_topology(DQC_DIR / "topology" / "topology_v2.json")
    nodes, info = create_qpu_nodes(config, topology, config.channel.fiber_depolar_rate)
    return nodes[info["LBNL-A"]["qpu_id"] - 1]


def _check_memory(processor, t1, t2):
    for position in processor.mem_positions:
        memory = position.models["noise_model"]
        assert isinstance(memory, T1T2NoiseModel)
        assert (memory.properties["T1"], memory.properties["T2"]) == (t1, t2)


def test_dqc_physical_instruction_table(config):
    config.qpu.update(one_q_depolar_prob=.01, two_q_depolar_prob=.02,
                      emission_fidelity=.93, collection_efficiency=.82)
    config.gate_durations.update(one_q_gate_duration=1100, two_q_gate_duration=2200)
    config.memory.update(T1=72000, T2=48000)
    processor = _node_a(config).qmemory
    _check_memory(processor, 72000, 48000)
    assert not processor.fallback_to_nonphysical
    # The builder constructs a fresh IInit instance. Match by instruction name.
    table = {p.instruction.name: p for p in processor.get_physical_instructions()}
    one = (gates.INSTR_H, gates.INSTR_X, gates.INSTR_Z, gates.INSTR_S,
           gates.INSTR_ROT_X, gates.INSTR_ROT_Y, gates.INSTR_ROT_Z)
    multi = (gates.INSTR_CNOT, gates.INSTR_CROT_Z, gates.INSTR_TOFFOLI, gates.INSTR_CCX)
    instant = (gates.INSTR_INIT, gates.INSTR_MEASURE, gates.INSTR_MEASURE_X,
               gates.INSTR_EMIT, DQC_EMIT)
    assert set(table) == {gate.name for gate in one + multi + instant}
    for gate in one + multi + instant:
        instruction = table[gate.name]
        assert instruction.parallel == (gate is gates.INSTR_INIT)
        assert instruction.topology is None and instruction.apply_q_noise_after
        model = instruction.quantum_noise_model
        if gate in instant:
            assert instruction.duration == 0
            if gate is DQC_EMIT:
                assert isinstance(model, CustomEmissionNoiseModel)
                assert (model.fidelity, model.collection_efficiency) == (.93, .82)
            else:
                assert model is None
        else:
            assert instruction.duration == (1100 if gate in one else 2200)
            # DQC uses an independent mixture on each operand, even on CX.
            assert isinstance(model, DepolarNoiseModel)
            assert model.properties["time_independent"]
            assert model.properties["depolar_rate"] == (.01 if gate in one else .02)


def test_dqc_cnot_noise_is_independent_on_each_operand(config):
    ns.set_qstate_formalism(ns.QFormalism.DM)
    config.qpu.two_q_depolar_prob = .2
    processor = _node_a(config).qmemory
    cnot, = processor.get_physical_instructions(instruction=gates.INSTR_CNOT)
    pair = qapi.create_qubits(2)
    cnot.quantum_noise_model.error_operation(pair)
    # Each operand of |00> flips with probability .2/2, so P(11) = .01.
    np.testing.assert_allclose(qapi.reduced_dm(pair), np.diag([.81, .09, .09, .01]), atol=1e-12)


def test_dqc_emission_fidelity_is_bell_overlap(config):
    ns.set_qstate_formalism(ns.QFormalism.DM)
    config.qpu.update(emission_fidelity=.93, collection_efficiency=1.)
    processor = _node_a(config).qmemory
    emit, = processor.get_physical_instructions(instruction=DQC_EMIT)
    pair = qapi.create_qubits(2)
    qapi.operate(pair[0], ns.H)
    qapi.operate(pair, ns.CNOT)
    emit.quantum_noise_model.error_operation([pair[0]])
    assert qapi.fidelity(pair, ns.b00, squared=True) == pytest.approx(.93)


def test_ft_physical_instruction_table():
    profile = PhysicalProfile(
        p_1q=.01, p_2q=.02, p_reset=.03, p_meas=.04, p_idle=.05, idle_padding=True,
        dur_init_ns=700, dur_h_ns=900, dur_1q_ns=1100, dur_cnot_ns=2200,
        dur_meas_ns=3100, t1_ns=72000, t2_ns=48000,
    )
    processor = make_processor("patch", 17, profile)
    _check_memory(processor, 72000, 48000)
    assert not processor.fallback_to_nonphysical
    table = {p.instruction: p for p in processor.get_physical_instructions()}
    expected = {
        gates.INSTR_INIT: (700, BitFlipNoiseModel, .03),
        gates.INSTR_H: (900, SingleQubitDepolarNoiseModel, .01),
        gates.INSTR_X: (1100, SingleQubitDepolarNoiseModel, .01),
        gates.INSTR_Z: (1100, SingleQubitDepolarNoiseModel, .01),
        gates.INSTR_CNOT: (2200, TwoQubitDepolarNoiseModel, .02),
        gates.INSTR_MEASURE: (3100, BitFlipNoiseModel, .04),
        gates.INSTR_I: (2200, SingleQubitDepolarNoiseModel, .05),
    }
    assert table.keys() == expected.keys()
    for gate, (duration, channel, probability) in expected.items():
        instruction = table[gate]
        assert instruction.parallel and instruction.topology is None
        assert instruction.duration == duration
        assert instruction.apply_q_noise_after == (gate is not gates.INSTR_MEASURE)
        model = instruction.quantum_noise_model
        assert isinstance(model, channel)
        key = "flip_prob" if channel is BitFlipNoiseModel else "depolar_prob"
        assert model.properties[key] == probability


@pytest.mark.parametrize("mode, init_ns, round_ns", [
    ("dqc", 0, 296800), ("ft", 1000, 85900),
])
def test_default_d3_processor_timing(config, mode, init_ns, round_ns):
    if mode == "dqc":
        processor = _node_a(config).qmemory
        _check_memory(processor, 1e15, 1e15)
        assert all(p.quantum_noise_model is None for p in processor.get_physical_instructions()
                   if p.instruction != DQC_EMIT)
    else:
        processor = make_processor("patch", 40, PhysicalProfile())
        assert all(p.models["noise_model"] is None for p in processor.mem_positions)
    layout = SurfaceCodeLayout(3)
    mapping = list(range(20, 37))
    processor.execute_program(make_program(initialize(layout.total_qubits)), qubit_mapping=mapping)
    ns.sim_run()
    assert ns.sim_time() == init_ns
    program = make_program(patch_round(layout))
    processor.execute_program(program, qubit_mapping=mapping)
    ns.sim_run()
    assert ns.sim_time() - init_ns == round_ns
    assert set(program.output) - {"last"} == {s.name for s in layout.all_stabilizers}


class _LostSpectator(AssertionError):
    """Only the final observed teardown defect is expected to fail."""


@pytest.mark.xfail(raises=_LostSpectator, strict=True, reason="P1.5.3 must detach borrowed memory")
def test_borrowed_session_preserves_spectator(config, monkeypatch):
    # Reproduce the specification §2.2 probe until a public borrowing API exists.
    profile = PhysicalProfile()
    monkeypatch.setattr(QPUNodeBuilder, "_create_qpu",
                        lambda self, name, num_positions: make_processor(name, num_positions, profile))
    processor = _node_a(config).qmemory
    assert processor.num_positions == 40
    spectator, = ns.qubits.create_qubits(1)
    ns.qubits.operate(spectator, ns.X)
    processor.put(spectator, positions=[39])
    monkeypatch.setattr(netsquid_stab, "make_processor", lambda *_: processor)
    spec = StateSessionSpec("run", "borrow", (QpuSpec(1, 40, profile),))
    binding = tuple(PositionBinding(1, i, "patch", 1) for i in range(20, 37))
    service = QpuExecutionService(netsquid_stab.NetSquidStabBackend(), spec,
                                  is_live=binding.__contains__, now_ns=ns.sim_time)
    try:
        init = service.submit(ProgramRequest("run", "patch", "init", 1, initialize(17), binding))
        cycle = patch_round(SurfaceCodeLayout(3))
        pending = service.submit(ProgramRequest("run", "patch", "round", 1, cycle, binding))
        ns.sim_run()
        assert init.result(timeout=0).finished_ns == 1000
        result = pending.result(timeout=0)
        assert len(result.records) == 8
        assert result.finished_ns == ns.sim_time() == 86900
        assert all(p.is_empty for p in processor.mem_positions[:20])
        assert all(not p.is_empty for p in processor.mem_positions[20:37])
        assert processor.peek(39)[0] is spectator
    finally:
        service.close().result(timeout=0)
    assert ns.sim_time() == 86900
    if processor.mem_positions[39].is_empty:
        raise _LostSpectator("Closing the borrowed session discarded position 39")
    assert processor.peek(39)[0] is spectator
    assert ns.qubits.measure(spectator)[0] == 1
