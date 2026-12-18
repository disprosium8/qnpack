"""Exercise admission, action receipts and cleanup without a quantum simulator."""

from concurrent.futures import CancelledError, Future
from dataclasses import replace

import pytest

from qnpack.ft.codes.surface_code import DistributedSurgeryLayout
from qnpack.ft.codes.surface_code.templates import initialize, measure_data, node_round
from qnpack.ft.execution import (
    Instruction, PositionBinding, ProgramRequest, ProgramTemplate, QpuExecutionService,
    QpuSpec, RawObservation, StateCapabilities, StateReceipt, StateSessionSpec,
)
from qnpack.ft.execution.program import OPCODES
from qnpack.ft.hardware import PhysicalProfile


class Recorder:
    """One manually clocked session. The test supplies raw bits and event times."""

    def __init__(self):
        self.clock = 0
        self.requests = []
        self.pending = {}
        self.closed = []
        self.caps = StateCapabilities("recording", OPCODES, frozenset())
        self.spec = None

    def capabilities(self):
        return self.caps

    def validate(self, spec):
        assert spec.qpus

    def open(self, spec):
        self.spec = spec
        return self

    def submit(self, request):
        self.requests.append(request)
        pending = Future()
        self.pending[request.sequence] = pending
        return pending

    def finish(self, sequence, /, **changes):
        req = self.requests[sequence]
        self.clock = max(a.end_ns for a in req.actions)
        records = tuple(RawObservation(a.event_id, a.measurement_id, a.end_ns, 1)
                        for a in req.actions if a.measurement_id is not None)
        receipt = StateReceipt(req.program.run_id, req.session_id, sequence,
                               tuple(a.event_id for a in req.actions), records)
        self.pending[sequence].set_result(replace(receipt, **changes))

    def close(self, reason):
        self.closed.append(reason)


def service(recorder, profile=PhysicalProfile(), live=lambda b: True, couplings=None):
    spec = StateSessionSpec("run", "shot", (QpuSpec(1, 5, profile, couplings),
                                            QpuSpec(2, 5, profile)))
    return QpuExecutionService(recorder, spec, now_ns=lambda: recorder.clock, is_live=live)


def request(pid, template, qpu=1, positions=(4, 1)):
    binding = tuple(PositionBinding(qpu, i, "lease", 1) for i in positions)
    return ProgramRequest("run", "op", pid, qpu, template, binding)


def test_replay_binding_lifetimes_and_outputs():
    recorder = Recorder()
    svc = service(recorder)
    init = request("init", initialize(2))
    first = svc.submit(init)
    assert svc.submit(init) is first
    with pytest.raises(ValueError, match="Conflicting"):
        svc.submit(replace(init, op_id="new"))
    second = svc.submit(request("read/1", measure_data(2, [1, 0], key_prefix="a/")))
    assert len(recorder.requests) == 1
    recorder.finish(0)
    assert first.result().touched == init.binding
    assert svc.submit(init) is first
    assert not second.done()
    actions = recorder.requests[1].actions
    assert [a.operands[0].binding.position for a in actions] == [1, 4]
    assert [a.measurement_id for a in actions] == [
        "run/shot/read%2F1/m/a%2F0", "run/shot/read%2F1/m/a%2F1"]
    assert [(a.start_ns, a.end_ns) for a in actions] == [(1000, 6000)] * 2
    recorder.finish(1)
    assert [r.value for r in second.result().records] == [1, 1]
    svc.submit(request("reset", initialize(2, [1])))
    assert recorder.requests[2].actions[0].operands[0].lifetime == 2
    recorder.finish(2)
    svc.close().result()


@pytest.mark.parametrize("caps", [
    StateCapabilities("compiled", OPCODES, frozenset(), execution="compiled_reference"),
    StateCapabilities("missing_noise", OPCODES, frozenset()),
])
def test_preflight_before_session_open(caps):
    recorder = Recorder()
    recorder.caps = caps
    with pytest.raises(ValueError):
        service(recorder, PhysicalProfile(p_2q=.1))
    assert recorder.spec is None


def test_bad_bindings_and_missing_initialization_never_dispatch():
    recorder = Recorder()
    svc = service(recorder, couplings=frozenset({(1, 4)}))
    with pytest.raises(ValueError, match="Aliased"):
        request("bad", initialize(2), positions=(1, 1))
    with pytest.raises(ValueError, match="span"):
        replace(request("bad", initialize(2)), qpu_id=2)
    with pytest.raises(ValueError, match="capacity"):
        svc.submit(request("bad", initialize(2), positions=(0, 5)))
    with pytest.raises(ValueError, match="coupling"):
        svc.submit(request("bad", ProgramTemplate("cx", 2, ((Instruction("cnot", (0, 1)),),))))
    with pytest.raises(ValueError, match="padding"):
        svc.submit(request("bad", replace(initialize(2), idle_padding=True)))
    seam = node_round(DistributedSurgeryLayout(3), "a", "xx_merge")
    with pytest.raises(ValueError, match="Bell pair"):
        svc.submit(request("seam", seam, positions=range(seam.num_positions)))
    with pytest.raises(ValueError, match="Initialize"):
        svc.submit(request("empty", measure_data(2, [0]))).result()
    assert not recorder.requests
    svc.close().result()


def test_conflicts_and_unknown_operations_fail_at_construction():
    with pytest.raises(ValueError, match="Unsupported"):
        Instruction("rz", (0,))
    with pytest.raises(ValueError, match="Conflicting"):
        ProgramTemplate("bad", 2, ((Instruction("cnot", (0, 1)), Instruction("h", (1,))),))
    with pytest.raises(ValueError, match="Duplicate"):
        ProgramTemplate("bad", 2, ((Instruction("measure", (0,), "m"),
                                    Instruction("measure", (1,), "m")),))
    with pytest.raises(ValueError, match="outside"):
        ProgramTemplate("bad", 1, ((Instruction("x", (1,)),),))


@pytest.mark.parametrize("corrupt", [{"sequence": 9}, {"session_id": "other"},
                                     {"completed": ()}, {"records": ()}])
def test_bad_receipt_invalidates_the_shot_and_drains_other_processors(corrupt):
    recorder = Recorder()
    svc = service(recorder)
    first = svc.submit(request("first", initialize(2)))
    measured = svc.submit(request("measured", measure_data(2, [0])))
    recorder.finish(0)
    first.result()
    pending = svc.submit(request("other", initialize(2), qpu=2))
    queued = svc.submit(request("queued", initialize(2)))
    recorder.finish(1, **corrupt)
    with pytest.raises(ValueError):
        measured.result()
    assert queued.cancelled() and not recorder.closed
    recorder.finish(2)
    with pytest.raises(RuntimeError, match="invalidated"):
        pending.result()
    assert recorder.closed == ["failed"]
    assert svc.close().done()


def test_lease_checked_before_queue_dispatch_and_on_completion():
    recorder = Recorder()
    epoch = {4: 1, 1: 1}
    svc = service(recorder, live=lambda b: epoch[b.position] == b.epoch)
    first = svc.submit(request("one", initialize(1), positions=(4,)))
    stale = svc.submit(request("two", initialize(1), positions=(1,)))
    epoch[1] += 1
    recorder.finish(0)
    first.result()
    with pytest.raises(ValueError, match="stale"):
        stale.result()
    assert len(recorder.requests) == 1
    pending = svc.submit(request("three", initialize(1), positions=(4,)))
    epoch[4] += 1
    recorder.finish(1)
    with pytest.raises(ValueError, match="stale"):
        pending.result()
    assert recorder.closed == ["failed"]


def test_cancellation_and_idempotent_close_at_safe_boundary():
    recorder = Recorder()
    svc = service(recorder)
    first = svc.submit(request("first", initialize(2)))
    second = svc.submit(request("second", initialize(2)))
    other = svc.submit(request("other", initialize(2), qpu=2))
    svc.cancel("first", "stop")
    drained = svc.close("abort")
    assert svc.close() is drained
    assert not drained.done() and not first.done()
    assert second.cancelled()
    with pytest.raises(RuntimeError, match="closed"):
        svc.submit(request("late", initialize(2)))
    recorder.finish(0)
    with pytest.raises(CancelledError, match="stop"):
        first.result()
    assert not drained.done()
    recorder.finish(1)
    with pytest.raises(CancelledError, match="stop"):
        other.result()
    assert drained.done() and recorder.closed == ["stop"]
    assert len(recorder.requests) == 2


def test_failed_completion_settles_before_close_callbacks():
    recorder = Recorder()
    svc = service(recorder)
    first = svc.submit(request("first", initialize(2)))
    flags = []
    svc.close().add_done_callback(lambda _: flags.append(first.done()))
    recorder.finish(0, sequence=10)
    assert flags == [True]
    with pytest.raises(ValueError, match="Stale"):
        first.result()
