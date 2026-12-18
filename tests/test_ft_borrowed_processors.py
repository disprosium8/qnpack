"""V43. Exclusive native dispatch with safe detach at a program boundary."""

from dataclasses import replace

import netsquid as ns
from netsquid.components import QuantumProcessor
from netsquid.components.instructions import INSTR_MEASURE
import pytest

from qnpack.ft.codes.surface_code.templates import initialize, measure_data
from qnpack.ft.execution import (
    PositionBinding, ProgramRequest, QpuExecutionService, QpuSpec, StateSessionSpec,
    native, netsquid_stab,
)
from qnpack.ft.hardware import PhysicalProfile


PROFILE = PhysicalProfile(dur_init_ns=10, dur_meas_ns=20)


@pytest.fixture(autouse=True)
def stab():
    formalism = ns.get_qstate_formalism()
    rng = ns.get_random_state().get_state()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    ns.set_random_state(seed=731)
    yield
    ns.sim_reset()
    ns.set_qstate_formalism(formalism)
    ns.get_random_state().set_state(rng)


def _processor(name="local"):
    return native.make_processor(name, 3, PROFILE)


def _open(processors, ids=(1,), session="session", profile=PROFILE):
    spec = StateSessionSpec("run", session, tuple(QpuSpec(qid, 3, profile) for qid in ids))
    backend = netsquid_stab.NetSquidStabBackend(borrowed_processors=processors)
    return QpuExecutionService(backend, spec, is_live=lambda b: b.epoch == 1, now_ns=ns.sim_time)


def _request(pid="init", template=None):
    return ProgramRequest("run", "op", pid, 1, template or initialize(1),
                          (PositionBinding(1, 0, "lease", 1),))


@pytest.mark.parametrize("bad", ["absent", "extra", "bool", "alias", "capacity", "noise", "order"])
def test_preflight_rejects_entire_map_without_registration_or_mutation(bad):
    a, b = _processor("a"), _processor("b")
    spectator, = ns.qubits.create_qubits(1)
    a.put(spectator, positions=[2])
    processors = {1: a, 2: b}
    if bad == "absent":
        processors.pop(2)
    elif bad == "extra":
        processors[3] = _processor()
    elif bad == "bool":
        processors = {True: a, 2: b}
    elif bad == "alias":
        processors[2] = a
    elif bad == "capacity":
        processors[2] = native.make_processor("small", 2, PROFILE)
    elif bad == "noise":
        processors[2] = native.make_processor("noisy", 3, replace(PROFILE, p_2q=.1))
    else:
        measurement, = b.get_physical_instructions(instruction=INSTR_MEASURE)
        measurement.apply_q_noise_after = True
    with pytest.raises(ValueError):
        _open(processors, (1, 2))
    assert ns.sim_time() == 0 and a.peek(2)[0] is spectator
    _open({1: a}).close().result(timeout=0)


def test_busy_or_competing_dispatcher_cannot_claim_any_processor():
    a, b = _processor("a"), _processor("b")
    b.execute_program(native.make_program(initialize(1)), qubit_mapping=[2])
    with pytest.raises(RuntimeError, match="busy"):
        _open({1: a, 2: b}, (1, 2))
    assert ns.sim_time() == 0 and b.busy
    ns.sim_run()
    service = _open({1: b})
    with pytest.raises(RuntimeError, match="registered"):
        _open({1: a, 2: b}, (1, 2), "other")
    _open({1: a}).close().result(timeout=0)
    service.submit(_request())
    closed = service.close()
    assert not closed.done()
    with pytest.raises(RuntimeError, match="registered"):
        _open({1: b}, session="other")
    ns.sim_run()
    closed.result(timeout=0)
    _open({1: b}, session="next").close().result(timeout=0)
    assert b.peek(2)[0] is not None


def test_external_observer_survives_reentrant_close_and_a_new_session():
    processor = _processor()
    observed = []
    processor.set_program_done_callback(lambda: observed.append(ns.sim_time()), once=False)
    count = ns.sim_count_handlers()
    for session in ("first", "second"):
        service = _open({1: processor}, session=session)
        first = service.submit(_request())
        second = service.submit(_request("next"))
        closing = []
        second.add_done_callback(lambda _: closing.append(service.close()))
        ns.sim_run()
        assert first.result(timeout=0).finished_ns + 10 == second.result(timeout=0).finished_ns
        assert closing == [service.close()]
        closing[0].result(timeout=0)
        assert ns.sim_count_handlers() == count
    processor.execute_program(native.make_program(initialize(1)), qubit_mapping=[0])
    ns.sim_run()
    assert observed == [10, 20, 30, 40, 50]


def test_stale_processor_signals_do_not_finish_the_new_session():
    processor = _processor()
    first = _open({1: processor})
    processor._schedule_after(2, processor.evtype_program_done)
    processor._schedule_after(3, processor.evtype_program_fail)
    first.close().result(timeout=0)
    second = _open({1: processor}, session="next")
    pending = second.submit(_request())
    ns.sim_run(duration=5)
    assert processor.busy and not pending.done()
    ns.sim_run()
    assert pending.result(timeout=0).finished_ns == 10
    second.close().result(timeout=0)


def test_loss_of_registration_fails_before_publishing_and_fences_the_group():
    a, b = _processor("a"), _processor("b")
    service = _open({1: a, 2: b}, (1, 2))
    pending = service.submit(_request())
    queued = service.submit(_request("later"))
    other = object()
    a.properties[netsquid_stab._OWNER] = other
    ns.sim_run()
    with pytest.raises(RuntimeError, match="registration"):
        pending.result(timeout=0)
    assert queued.cancelled() and ns.sim_time() == 10
    with pytest.raises(RuntimeError, match="Cannot detach"):
        service.close().result(timeout=0)
    assert a.properties[netsquid_stab._OWNER] is other
    with pytest.raises(RuntimeError, match="registered"):
        _open({1: b})


def test_synchronous_execution_exception_unsubscribes_both_handlers():
    class RejectingProcessor(QuantumProcessor):
        def execute_program(self, *args, **kwargs):
            raise RuntimeError("injected execution failure")

    processor = RejectingProcessor("reject", num_positions=3,
                                   phys_instructions=native.physical_instructions(PROFILE))
    count = ns.sim_count_handlers()
    service = _open({1: processor})
    with pytest.raises(RuntimeError, match="injected"):
        service.submit(_request()).result(timeout=0)
    service.close().result(timeout=0)
    assert ns.sim_time() == 0 and ns.sim_count_handlers() == count
    _open({1: processor}, session="next").close().result(timeout=0)


def test_native_failure_releases_observers_without_resetting_memory():
    processor = _processor()
    spectator, = ns.qubits.create_qubits(1)
    processor.put(spectator, positions=[2])
    failures = []
    processor.set_program_fail_callback(lambda: failures.append(ns.sim_time()), once=False)
    count = ns.sim_count_handlers()
    service = _open({1: processor})
    init = service.submit(_request())
    ns.sim_run()
    init.result(timeout=0)
    # Simulate loss of a stored qubit just before a native measurement.
    processor.pop([0])
    read = service.submit(_request("measure", measure_data(1, (0,))))
    ns.sim_run()
    assert failures == [30] and read.exception(timeout=0) is not None
    service.close().result(timeout=0)
    assert processor.peek(2)[0] is spectator and ns.sim_count_handlers() == count
    next_service = _open({1: processor}, session="next")
    pending = next_service.submit(_request())
    ns.sim_run()
    assert pending.result(timeout=0).finished_ns == 40
    next_service.close().result(timeout=0)
    assert processor.peek(2)[0] is spectator and failures == [30]


def test_private_session_still_resets_its_own_processor(monkeypatch):
    processor = _processor()
    monkeypatch.setattr(netsquid_stab, "make_processor", lambda *_: processor)
    service = _open(None)
    service.submit(_request())
    ns.sim_run()
    assert not processor.mem_positions[0].is_empty
    service.close().result(timeout=0)
    assert processor.mem_positions[0].is_empty
