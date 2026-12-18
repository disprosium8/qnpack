"""Small STAB checks for the native FT execution backend."""

from itertools import product

import netsquid as ns
from netsquid.components.instructions import (
    INSTR_CNOT, INSTR_H, INSTR_I, INSTR_INIT, INSTR_MEASURE, INSTR_X, INSTR_Z,
)
from netsquid.components.models.qerrormodels import T1T2NoiseModel
from netsquid.qubits import operators as ops
import pytest

from qnpack.ft.execution import Instruction, ProgramTemplate, noise_models
from qnpack.ft.execution.native import make_processor, make_program
from qnpack.ft.hardware import PhysicalProfile


@pytest.fixture
def stab():
    previous = ns.get_qstate_formalism()
    rng_state = ns.get_random_state().get_state()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    yield
    ns.sim_reset()
    ns.set_qstate_formalism(previous)
    ns.get_random_state().set_state(rng_state)


def test_parallel_batch_and_measurement_times(stab):
    profile = PhysicalProfile(
        dur_init_ns=2, dur_h_ns=3, dur_1q_ns=5, dur_cnot_ns=11,
        dur_meas_ns=13, idle_padding=True, p_idle=.2,
    ).without_noise()
    processor = make_processor("node", 5, profile)
    template = ProgramTemplate("parallel", 3, (
        tuple(Instruction("init", (q,)) for q in range(3)),
        (Instruction("h", (0,)), Instruction("x", (1,))),
        (Instruction("z", (0,)),),
        (Instruction("h", (0,)),),
        (Instruction("cnot", (0, 1)), Instruction("idle", (2,))),
        (Instruction("measure", (0,), "c"), Instruction("measure", (1,), "t"),
         Instruction("measure", (2,), "spectator")),
    ), idle_padding=True)
    program = make_program(template)
    processor.execute_program(program, qubit_mapping=[4, 1, 2])
    # The spectator idle starts at t=2 even though emitted alongside the
    # dependent CNOT, which must wait for H-Z-H to finish at t=13.
    assert processor.sequence_end_time == 37
    ns.sim_run(duration=26)
    assert "spectator" not in program.output
    ns.sim_run(duration=1)
    assert program.output["spectator"] == [0]
    assert "c" not in program.output and "t" not in program.output
    ns.sim_run()
    assert ns.sim_time() == 37
    assert program.output["c"] == [1] and program.output["t"] == [0]
    assert processor.mem_positions[0].is_empty and processor.mem_positions[3].is_empty
    assert make_program(template).output.keys().isdisjoint(template.output_keys)


@pytest.mark.parametrize("reset,measure,expected", [
    (0, 0, 0), (1, 0, 1), (0, 1, 1), (1, 1, 0),
])
def test_reset_after_init_and_flip_before_readout(stab, reset, measure, expected):
    profile = PhysicalProfile(p_reset=reset, p_meas=measure)
    processor = make_processor("node", 1, profile)
    program = make_program(ProgramTemplate("read", 1, (
        (Instruction("init", (0,)),),
        (Instruction("measure", (0,), "result"),),
    )))
    processor.execute_program(program)
    ns.sim_run()
    assert program.output["result"] == [expected]
    assert ns.sim_time() == profile.dur_init_ns + profile.dur_meas_ns


def test_physical_models_and_noiseless_timing(stab):
    profile = PhysicalProfile(
        p_1q=.01, p_2q=.02, p_meas=.03, p_reset=.04, p_idle=.05,
        idle_padding=True, t1_ns=72000, t2_ns=48000,
    )
    noisy = make_processor("noisy", 2, profile)
    quiet = make_processor("quiet", 2, profile.without_noise())
    for p in noisy.mem_positions:
        memory = p.models["noise_model"]
        assert isinstance(memory, T1T2NoiseModel)
        assert (memory.properties["T1"], memory.properties["T2"]) == (72000, 48000)
    assert all(p.models["noise_model"] is None for p in quiet.mem_positions)
    assert not noisy.fallback_to_nonphysical and not quiet.fallback_to_nonphysical
    disabled = {g.instruction: g for g in quiet.get_physical_instructions()}
    enabled = {g.instruction: g for g in noisy.get_physical_instructions()}
    assert enabled.keys() == disabled.keys() == {
        INSTR_INIT, INSTR_H, INSTR_CNOT, INSTR_MEASURE, INSTR_X, INSTR_Z, INSTR_I,
    }
    for gate, model in enabled.items():
        assert model.parallel and disabled[gate].parallel
        assert model.duration == disabled[gate].duration
        assert disabled[gate].quantum_noise_model is None
        assert model.apply_q_noise_after == (gate != INSTR_MEASURE)
    for gate in (INSTR_H, INSTR_X, INSTR_Z, INSTR_I):
        channel = enabled[gate].quantum_noise_model
        assert isinstance(channel, noise_models.SingleQubitDepolarNoiseModel)
        assert channel.properties["depolar_prob"] == (.05 if gate == INSTR_I else .01)
    joint = enabled[INSTR_CNOT].quantum_noise_model
    assert isinstance(joint, noise_models.TwoQubitDepolarNoiseModel)
    assert joint.properties["depolar_prob"] == .02
    assert enabled[INSTR_MEASURE].quantum_noise_model.properties["flip_prob"] == .03
    assert enabled[INSTR_INIT].quantum_noise_model.properties["flip_prob"] == .04


def test_single_qubit_pauli_weights(monkeypatch):
    calls = []
    monkeypatch.setattr(noise_models.qapi, "apply_pauli_noise",
                        lambda q, weights: calls.append((q, weights)))
    noise_models.SingleQubitDepolarNoiseModel(.3).error_operation(["q"])
    assert calls == [("q", pytest.approx((.7, .1, .1, .1)))]


def test_memory_exposure_excludes_time_in_gates(stab, monkeypatch):
    profile = PhysicalProfile(
        dur_init_ns=2, dur_1q_ns=5, dur_cnot_ns=11, t1_ns=72000, t2_ns=48000,
    )
    processor = make_processor("node", 2, profile)
    waits = []

    def record(qubits, delta_time=0, **kwargs):
        if delta_time:
            waits.append(delta_time)

    for position in processor.mem_positions:
        monkeypatch.setattr(position.models["noise_model"], "error_operation", record)
    program = make_program(ProgramTemplate("wait", 2, (
        (Instruction("init", (0,)), Instruction("init", (1,))),
        (Instruction("x", (1,)),),
        (Instruction("cnot", (0, 1)),),
    )))
    processor.execute_program(program)
    ns.sim_run()
    assert ns.sim_time() == 18
    assert waits == [5]  # Control waits for target X. Neither waits during CX.


def test_joint_channel_draws_each_nonidentity_pair_once(monkeypatch):
    # Drive the 15 equiprobable choices directly, avoiding statistical tests.
    choices = iter(range(15))

    class Draws:
        def random_sample(self):
            return 0.

        def randint(self, upper):
            assert upper == 15
            return next(choices)

    monkeypatch.setattr(noise_models.simtools, "get_random_state", Draws)
    applied = {}
    monkeypatch.setattr(noise_models.qapi, "operate", applied.__setitem__)
    channel = noise_models.TwoQubitDepolarNoiseModel(1.)
    for pair in list(product((ops.I, ops.X, ops.Y, ops.Z), repeat=2))[1:]:
        applied.clear()
        channel.error_operation(["c", "t"])
        assert (applied.get("c", ops.I), applied.get("t", ops.I)) == pair
