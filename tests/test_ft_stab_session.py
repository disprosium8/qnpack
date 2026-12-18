"""Small live programs through the same I07 service used by the recording double."""

from concurrent.futures import CancelledError
from dataclasses import replace

import netsquid as ns
import pytest

from qnpack.ft.codes.surface_code import SurfaceCodeLayout
from qnpack.ft.codes.surface_code.templates import initialize, measure_data, patch_round
from qnpack.ft.execution import (
    Instruction, PositionBinding, ProgramRequest, ProgramTemplate, QpuExecutionService,
    QpuSpec, StateSessionSpec,
)
from qnpack.ft.execution.netsquid_stab import NetSquidStabBackend
from qnpack.ft.hardware import PhysicalProfile


@pytest.fixture
def stab():
    previous = ns.get_qstate_formalism()
    state = ns.get_random_state().get_state()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    ns.set_random_state(seed=731)
    yield
    ns.sim_reset()
    ns.set_qstate_formalism(previous)
    ns.get_random_state().set_state(state)


def _request(pid, template, qpu=1):
    binding = tuple(PositionBinding(qpu, pos, f"lease-{qpu}", 3)
                    for pos in (4, 1)[:template.num_positions])
    return ProgramRequest("run", "op", pid, qpu, template, binding)


def _service():
    profiles = (PhysicalProfile(dur_init_ns=10, dur_1q_ns=20, dur_meas_ns=5),
                PhysicalProfile(dur_init_ns=30))
    spec = StateSessionSpec("run", "shot", tuple(
        QpuSpec(i, 5, p, frozenset({(4, 1)})) for i, p in enumerate(profiles, 1)))
    return QpuExecutionService(NetSquidStabBackend(), spec,
                               is_live=lambda b: b.epoch == 3, now_ns=ns.sim_time)


def test_requires_runner_selected_stab(stab):
    ns.set_qstate_formalism(ns.QFormalism.KET)
    with pytest.raises(ValueError, match="STAB"):
        _service()
    assert ns.get_qstate_formalism() == ns.QFormalism.KET
    assert ns.sim_time() == 0


def test_shared_session_parallel_qpus_and_serial_programs(stab):
    service = _service()
    long = service.submit(_request("long", initialize(2), 2))
    short = service.submit(_request("short", initialize(2)))
    mutate = ProgramTemplate("flip", 2, ((Instruction("x", (0,)),),))
    command = _request("mutate", mutate)
    flipped = service.submit(command)
    assert service.submit(command) is flipped
    data = service.submit(_request("read", measure_data(2, (0, 1))))
    assert ns.sim_time() == 0
    ns.sim_run(duration=15)
    assert short.result(timeout=0).finished_ns == 10
    assert not long.done() and not flipped.done() and not data.done()
    ns.sim_run()
    assert long.result(timeout=0).finished_ns == 30
    assert flipped.result(timeout=0).started_ns == 10
    assert flipped.result().finished_ns == 30
    assert service.submit(command) is flipped
    result = data.result(timeout=0)
    assert result.finished_ns == 35
    assert [r.value for r in result.records] == [1, 0]
    assert [b.position for b in result.touched] == [4, 1]
    assert service.close().done()
    assert ns.sim_time() == 35


def test_state_survives_across_templates_and_measurement_ids(stab):
    service = _service()
    bell = ProgramTemplate("bell", 2, (
        (Instruction("h", (0,)),), (Instruction("cnot", (0, 1)),),
    ))
    # Inverse after a submission boundary checks coherence, including the phase.
    inverse = replace(bell, template_id="inverse", layers=bell.layers[::-1])
    layers = (initialize(2), bell, inverse, measure_data(2, (0, 1)),
              initialize(2), bell, measure_data(2, (0, 1)))
    jobs = [service.submit(_request(str(i), t)) for i, t in enumerate(layers)]
    ns.sim_run()
    first, last = jobs[3].result(timeout=0), jobs[-1].result(timeout=0)
    assert [r.value for r in first.records] == [0, 0]
    assert last.records[0].value == last.records[1].value
    assert len({r.measurement_id for r in first.records + last.records}) == 4
    assert service.close().done()


def test_records_keep_per_operand_time_in_output_order(stab):
    service = _service()
    probe = ProgramTemplate("two-times", 2, (
        initialize(2).layers[0], (Instruction("x", (0,)),),
        (Instruction("measure", (0,), "late"), Instruction("measure", (1,), "early")),
    ))
    future = service.submit(_request("probe", probe))
    ns.sim_run(duration=16)
    assert not future.done()
    ns.sim_run()
    result = future.result(timeout=0)
    assert [(r.value, r.measured_ns) for r in result.records] == [(1, 35), (0, 15)]
    assert result.finished_ns == 35
    assert service.close().done()


def test_cancel_active_batch_fences_pending_work(stab):
    service = _service()
    init = service.submit(_request("init", initialize(2)))
    later = service.submit(_request("later", measure_data(2, (0, 1))))
    service.cancel("init", "stop")
    closed = service.close()
    assert later.cancelled() and not closed.done()
    ns.sim_run()
    assert ns.sim_time() == 10
    with pytest.raises(CancelledError):
        init.result(timeout=0)
    assert closed.done() and closed.exception() is None


def test_untimed_reference_guard():
    zero = PhysicalProfile(dur_init_ns=0, dur_h_ns=0, dur_1q_ns=0, dur_cnot_ns=0, dur_meas_ns=0)
    for invalid in (replace(zero, p_reset=.01), replace(zero, idle_padding=True),
                    replace(zero, dur_h_ns=1), replace(zero, t1_ns=1000, t2_ns=900)):
        with pytest.raises(ValueError, match="Untimed reference"):
            QpuSpec(1, 17, invalid, untimed_reference=True)
    with pytest.raises(ValueError, match="boolean"):
        QpuSpec(1, 17, zero, untimed_reference=1)


@pytest.mark.parametrize("untimed", [True, False])
def test_noiseless_batch_retains_all_measurements(stab, untimed):
    layout = SurfaceCodeLayout(3)
    width = layout.total_qubits
    profile = (PhysicalProfile(dur_init_ns=0, dur_h_ns=0, dur_1q_ns=0, dur_cnot_ns=0, dur_meas_ns=0)
               if untimed else PhysicalProfile(p_2q=.01).without_noise())
    qpu = QpuSpec(1, width, profile, untimed_reference=untimed)
    spec = StateSessionSpec("run", "shot", (qpu,))
    service = QpuExecutionService(NetSquidStabBackend(), spec,
                                  is_live=lambda b: True, now_ns=ns.sim_time)
    binding = tuple(PositionBinding(1, i, "patch", 1) for i in range(width))
    for template in (initialize(width), patch_round(layout)):
        job = service.submit(ProgramRequest("run", "op", template.template_id, 1, template, binding))
        ns.sim_run()
        result = job.result(timeout=0)
    assert len(result.records) == 8
    assert (ns.sim_time() == 0) is untimed
    assert service.close().done()
