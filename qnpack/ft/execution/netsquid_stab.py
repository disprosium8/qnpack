"""Live local Clifford backend. The caller owns the clock, RNG and formalism."""

from collections.abc import Mapping
from concurrent.futures import Future
from math import isclose

import netsquid as ns
import pydynaa as pd
from netsquid.components import QuantumProcessor
from netsquid.components.qprocessor import ProcessorStatus

from .native import _emit_program, make_processor, noise_model_ids, validate_processor
from .program import OPCODES
from .state import RawObservation, StateCapabilities, StateReceipt, StateRequest, StateSessionSpec


# NetSquid processors cannot be weak-referenced. Keep an opaque token on the
# component, with no global registry or reference back to the session.
_OWNER = "qnpack_ft_registration"


def _require_stab():
    if ns.get_qstate_formalism() != ns.QFormalism.STAB:
        raise ValueError("Runner must select NetSquid STAB before opening or using a session")


def _in_flight(processor):
    return processor.busy or processor.status == ProcessorStatus.PAUSED


class NetSquidStabBackend:
    """Create private processors by default, or exclusively borrow a live mapping.

    Only the network owner may tear down borrowed processors. During a loan
    the caller must route all submissions through the execution service.
    """

    def __init__(self, *, borrowed_processors: Mapping[int, QuantumProcessor] | None = None):
        if borrowed_processors is not None and not isinstance(borrowed_processors, Mapping):
            raise TypeError("Expected a mapping from QPU IDs to borrowed processors")
        self._borrowed = None if borrowed_processors is None else dict(borrowed_processors)

    def capabilities(self) -> StateCapabilities:
        return StateCapabilities("netsquid_stab", OPCODES, frozenset({
            "pauli1", "pauli2", "flip", "netsquid_stab_t1t2_pauli",
        }))

    def validate(self, spec: StateSessionSpec) -> None:
        _require_stab()
        processors = self._borrowed
        if processors is None:
            return
        if (any(type(key) is not int for key in processors)
                or set(processors) != {q.qpu_id for q in spec.qpus}):
            raise ValueError("Borrowed processors must match the session QPU IDs exactly")
        if len({id(p) for p in processors.values()}) != len(processors):
            raise ValueError("Cannot borrow the same processor under multiple QPU IDs")
        models = set()
        for qpu in spec.qpus:
            label = f"QPU {qpu.qpu_id}"
            processor = processors[qpu.qpu_id]
            if qpu.untimed_reference:
                raise ValueError("Untimed references require private processors")
            validate_processor(processor, qpu.num_positions, qpu.profile, label)
            if _OWNER in processor.properties:
                raise RuntimeError(f"{label} already registered to a session")
            if _in_flight(processor):
                raise RuntimeError(f"{label} is busy")
            local = noise_model_ids(processor)
            if models.intersection(local):
                raise ValueError(f"{label}: noise model shared between QPUs")
            models.update(local)

    def open(self, spec: StateSessionSpec):
        self.validate(spec)
        return _Session(spec, self._borrowed)


class _Session:
    def __init__(self, spec, borrowed):
        self._spec = spec
        self._qpus = {q.qpu_id: q for q in spec.qpus}
        self._owned = borrowed is None
        self._processors = {
            q.qpu_id: make_processor(f"{spec.session_id}-{q.qpu_id}", q.num_positions, q.profile)
            for q in spec.qpus
        } if self._owned else dict(borrowed)
        self._seen = {}
        self._program_ids = set()
        self._active = {}
        self._closed = False
        self._observer = pd.Entity()
        self._handlers = {}
        self._token = object()
        # Admission validated the entire set on the runner's thread. Roll
        # back a partial registration if a component refuses the property.
        try:
            for processor in self._processors.values():
                processor.add_property(_OWNER, self._token)
        except Exception:
            for processor in self._processors.values():
                if processor.properties.get(_OWNER) is self._token:
                    del processor.properties[_OWNER]
            raise

    def _unwatch(self, qid, processor):
        handler = self._handlers.get(qid)
        if handler is not None:
            for kind in (processor.evtype_program_done, processor.evtype_program_fail):
                self._observer._dismiss(handler, entity=processor, event_type=kind)
            del self._handlers[qid]

    def submit(self, request: StateRequest) -> Future[StateReceipt]:
        _require_stab()
        program = request.program
        if (self._closed or request.session_id != self._spec.session_id
                or program.run_id != self._spec.run_id):
            raise ValueError("Closed or foreign state session")
        prior = self._seen.get(request.sequence)
        if prior is not None:
            if prior[0] != request:
                raise ValueError("Conflicting state sequence")
            return prior[1]
        qid = program.qpu_id
        qpu = self._qpus[qid]
        processor = self._processors[qid]
        if processor.properties.get(_OWNER) is not self._token:
            raise RuntimeError("Lost processor registration")
        if request.sequence != len(self._seen) or request.profile != qpu.profile:
            raise ValueError("Invalid sequence or physical model")
        if program.program_id in self._program_ids:
            raise ValueError("Program already submitted under another sequence")
        if program.template.requires_bell_pairs:
            raise ValueError("Unsupported Bell pair handoff")
        if qid in self._active or _in_flight(processor):
            raise RuntimeError("Only one program may own a processor")
        # The native object executes the template. Its receipts must describe
        # those same actions, including ordered CNOT operands and readout keys.
        for op, action in zip(program.template.instructions, request.actions, strict=True):
            if (op.opcode != action.opcode
                    or tuple(program.binding[i] for i in op.operands)
                    != tuple(ref.binding for ref in action.operands)
                    or (op.output_key is None) != (action.measurement_id is None)):
                raise ValueError("Bound action differs from native template")
        mapping = [b.position for b in program.binding]
        native = _emit_program(program.template, physical=not qpu.untimed_reference)
        duration = processor.get_program_duration(native, qubit_mapping=mapping)
        if (request.actions[0].start_ns != ns.sim_time()
                or not isclose(ns.sim_time() + duration, max(a.end_ns for a in request.actions),
                               abs_tol=1e-6, rel_tol=0)):
            raise ValueError("Native processor and bound schedule disagree")

        pending = Future()
        pending.set_running_or_notify_cancel()
        self._seen[request.sequence] = request, pending
        self._program_ids.add(program.program_id)
        self._active[qid] = request

        def finish(error=None):
            if self._active.get(qid) is not request:
                return
            # Resolving the future can synchronously dispatch the next batch
            # or close this session. Remove both event paths first.
            del self._active[qid]
            try:
                self._unwatch(qid, processor)
                if processor.properties.get(_OWNER) is not self._token:
                    raise RuntimeError("Lost processor registration during execution")
                if error is not None:
                    raise error
                _require_stab()
                keys = program.template.output_keys
                if set(native.output) - {"last"} != set(keys):
                    raise ValueError("Unexpected native output keys")
                records = []
                measurements = (a for a in request.actions if a.measurement_id is not None)
                for key, action in zip(keys, measurements, strict=True):
                    bit, = native.output[key]
                    if bit not in (0, 1):
                        raise ValueError(f"Invalid bit for {key}")
                    records.append(RawObservation(action.event_id, action.measurement_id,
                                                  action.end_ns, int(bit)))
                receipt = StateReceipt(program.run_id, request.session_id, request.sequence,
                                       tuple(a.event_id for a in request.actions), tuple(records))
            except Exception as exc:
                pending.set_exception(exc)
            else:
                pending.set_result(receipt)

        def completed(event):
            # Processor events carry no request ID. An old notification can
            # arrive after rebind, while the next batch is still running.
            if event.type == processor.evtype_program_fail:
                if processor.status == ProcessorStatus.FAILED:
                    finish(processor.fail_exception or RuntimeError("Native program failed"))
            elif processor.status == ProcessorStatus.IDLE:
                finish()

        try:
            # Never replace the network owner's program callbacks.
            handler = self._handlers[qid] = pd.EventHandler(completed)
            for kind in (processor.evtype_program_done, processor.evtype_program_fail):
                self._observer._wait(handler, entity=processor, event_type=kind)
            processor.execute_program(native, qubit_mapping=mapping, error_on_fail=False)
        except Exception as exc:
            finish(exc)
        return pending

    def close(self, reason: str) -> None:
        if self._active:
            raise RuntimeError("Drain active programs before closing")
        if not self._closed:
            self._closed = True
            # A failed drain fences the entire group. Only network teardown
            # may reclaim it if the hardware is still active or ownership lost.
            if self._handlers or any(_in_flight(p) or p.properties.get(_OWNER) is not self._token
                                     for p in self._processors.values()):
                raise RuntimeError("Cannot detach an undrained or unregistered processor")
            for processor in self._processors.values():
                del processor.properties[_OWNER]
                if self._owned:
                    processor.reset()
            self._processors.clear()
            self._seen.clear()
            self._program_ids.clear()
