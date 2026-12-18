"""I07 admission and dispatch for a shot with one serial queue per processor."""

from collections import deque
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from math import isclose
from urllib.parse import quote

from qnpack.ft.hardware import PhysicalProfile

from .program import instruction_durations
from .state import (
    MemoryRef, PositionBinding, ProgramRequest, ProgramResult, QpuSpec,
    QuantumStateBackend, StateAction, StateReceipt, StateRequest, StateSessionSpec,
)


def _required_channels(profile: PhysicalProfile) -> set[str]:
    channels = set()
    if profile.p_1q or profile.p_idle:
        channels.add("pauli1")
    if profile.p_2q:
        channels.add("pauli2")
    if profile.p_meas or profile.p_reset:
        channels.add("flip")
    if profile.t1_ns:
        channels.add(profile.memory_model)
    return channels


def _check_binding(program: ProgramRequest, qpu: QpuSpec, live: Callable[[PositionBinding], bool]):
    if program.template.requires_bell_pairs:
        raise ValueError("Local execution has no Bell pair handoff")
    for b in program.binding:
        if b.position >= qpu.num_positions:
            raise ValueError(f"Position {b.position} exceeds capacity on QPU {qpu.qpu_id}")
        if not live(b):
            raise ValueError(f"Missing or stale lease for {b}")
    padding = program.template.idle_padding
    if padding is not None and padding != qpu.profile.idle_padding:
        raise ValueError("Template idle padding differs from the hardware profile")
    if qpu.couplings is not None:
        for op in program.template.instructions:
            if op.opcode == "cnot":
                edge = tuple(program.binding[i].position for i in op.operands)
                if edge not in qpu.couplings:
                    raise ValueError(f"Unsupported CNOT coupling {edge}")


def _bind(program: ProgramRequest, qpu: QpuSpec, session_id: str, sequence: int,
          start_ns: float, memory: dict[int, MemoryRef]) -> StateRequest:
    """Resolve operands and predict times without a barrier between disjoint layers."""
    prefix = "/".join(quote(s, safe="") for s in (program.run_id, session_id, program.program_id))
    duration = instruction_durations(qpu.profile)
    available = [start_ns] * program.template.num_positions
    current = memory.copy()
    actions = []
    for index, op in enumerate(program.template.instructions):
        refs = []
        for i in op.operands:
            binding = program.binding[i]
            ref = current.get(binding.position)
            if op.opcode == "init":
                ref = MemoryRef(binding, 1 if ref is None else ref.lifetime + 1)
                current[binding.position] = ref
            elif ref is None or ref.binding != binding:
                raise ValueError(f"Initialize position {binding.position} under its current lease first")
            refs.append(ref)
        start = max(available[i] for i in op.operands)
        end = start + duration[op.opcode]
        for i in op.operands:
            available[i] = end
        output = None if op.output_key is None else f"{prefix}/m/{quote(op.output_key, safe='')}"
        actions.append(StateAction(f"{prefix}/e/{index}", op.opcode, tuple(refs), start, end, output))
    return StateRequest(session_id, sequence, program, qpu.profile, tuple(actions))


def _result(request: StateRequest, receipt: StateReceipt, now: float) -> ProgramResult:
    program = request.program
    if (receipt.run_id, receipt.session_id, receipt.sequence) != (
            program.run_id, request.session_id, request.sequence):
        raise ValueError("Stale state receipt")
    if receipt.completed != tuple(a.event_id for a in request.actions):
        raise ValueError("Missing, repeated or unexpected event")
    measurements = [a for a in request.actions if a.measurement_id is not None]
    if len(measurements) != len(receipt.records):
        raise ValueError("Unexpected measurement count")
    for action, record in zip(measurements, receipt.records):
        if (record.event_id != action.event_id or record.measurement_id != action.measurement_id
                or record.basis != "Z" or record.value not in (0, 1)
                or record.measured_ns != action.end_ns):
            raise ValueError("Invalid physical observation")
    if not isclose(now, max(a.end_ns for a in request.actions), rel_tol=0, abs_tol=1e-6):
        raise ValueError("Backend completion differs from the physical schedule")
    touched = tuple(dict.fromkeys(r.binding for a in request.actions for r in a.operands))
    return ProgramResult(program.run_id, program.op_id, program.program_id,
                         request.actions[0].start_ns, now, touched, receipt.records)


class QpuExecutionService:
    """One authority across a shot's processors, sharing a single live state session.

    The caller supplies the lease check and simulation clock. Use completion
    callbacks or inspect futures after driving the runner. Never block the
    simulation thread. Cancel queued work via its future. Active batches drain
    at their boundary on close. A backend failure invalidates the whole shot.
    """

    def __init__(self, backend: QuantumStateBackend, spec: StateSessionSpec, *,
                 is_live: Callable[[PositionBinding], bool], now_ns: Callable[[], float]):
        self.spec = spec
        self._qpus = {q.qpu_id: q for q in spec.qpus}
        self._live = is_live
        self._now = now_ns
        self._caps = backend.capabilities()
        if self._caps.execution != "live":
            raise ValueError("Live state execution required")
        for qpu in spec.qpus:
            missing = _required_channels(qpu.profile) - self._caps.channels
            if missing:
                raise ValueError(f"Unsupported channels on QPU {qpu.qpu_id}: {sorted(missing)}")
        backend.validate(spec)
        self._session = backend.open(spec)
        self._sequence = 0
        self._seen: dict[str, tuple[ProgramRequest, Future]] = {}
        self._queues = {q: deque() for q in self._qpus}
        self._memory = {q: {} for q in self._qpus}
        self._active: dict[int, StateRequest] = {}
        self._abort_reason: str | None = None
        self._closing: Future | None = None
        self._failure = None

    def submit(self, program: ProgramRequest) -> Future[ProgramResult]:
        if self._closing is not None:
            raise RuntimeError("Session is closing or closed")
        if program.run_id != self.spec.run_id or program.qpu_id not in self._qpus:
            raise ValueError("Unknown run or QPU")
        previous = self._seen.get(program.program_id)
        if previous is not None:
            if previous[0] != program:
                raise ValueError("Conflicting program ID")
            return previous[1]
        unsupported = {op.opcode for op in program.template.instructions} - self._caps.operations
        if unsupported:
            raise ValueError(f"Unsupported operations: {sorted(unsupported)}")
        qpu = self._qpus[program.qpu_id]
        _check_binding(program, qpu, self._live)
        future = Future()
        self._seen[program.program_id] = (program, future)
        self._queues[qpu.qpu_id].append((program, future))
        self._dispatch(qpu.qpu_id)
        return future

    def _dispatch(self, qid):
        queue = self._queues[qid]
        while queue and qid not in self._active and self._closing is None:
            program, future = queue.popleft()
            if not future.set_running_or_notify_cancel():
                continue
            try:
                qpu = self._qpus[qid]
                _check_binding(program, qpu, self._live)
                request = _bind(program, qpu, self.spec.session_id, self._sequence,
                                self._now(), self._memory[qid])
            except Exception as exc:
                future.set_exception(exc)
                continue
            self._active[qid] = request
            self._sequence += 1
            try:
                pending = self._session.submit(request)
            except Exception as exc:
                pending = Future()
                pending.set_exception(exc)
            pending.add_done_callback(lambda done: self._complete(request, future, done))
            return

    def _complete(self, request, future, done):
        qid = request.program.qpu_id
        if self._active.get(qid) is not request:
            return
        try:
            if self._failure is not None:
                raise RuntimeError("Shot invalidated by prior backend failure")
            receipt = done.result()
            _check_binding(request.program, self._qpus[qid], self._live)
            result = _result(request, receipt, self._now())
        except Exception as exc:
            if self._failure is None:
                self._failure = exc
            self.close("failed")
            future.set_exception(exc)
        else:
            if self._abort_reason is None:
                for action in request.actions:
                    for ref in action.operands:
                        self._memory[qid][ref.binding.position] = ref
                future.set_result(result)
            else:
                future.set_exception(CancelledError(self._abort_reason))
        # Keep ownership through future callbacks, including reentrant close().
        del self._active[qid]
        if self._closing is None:
            self._dispatch(qid)
        else:
            self._drain()

    def cancel(self, program_id: str, reason: str) -> None:
        """Cancel queued work or abort the shot if physical work already started."""
        _, future = self._seen[program_id]
        if not future.done() and not future.cancel():
            self._abort_reason = reason
            self.close(reason)

    def close(self, reason: str = "complete") -> Future[None]:
        """Fence submissions now and reclaim processors at the final batch boundary."""
        if self._closing is None:
            self._closing = Future()
            self._closing.set_running_or_notify_cancel()
            self._reason = reason
            for queue in self._queues.values():
                while queue:
                    queue.popleft()[1].cancel()
        self._drain()
        return self._closing

    def _drain(self):
        if self._active or self._closing.done():
            return
        try:
            self._session.close(self._reason)
        except Exception as exc:
            self._closing.set_exception(exc)
        else:
            self._closing.set_result(None)
        finally:
            self._seen.clear()
            self._memory.clear()
