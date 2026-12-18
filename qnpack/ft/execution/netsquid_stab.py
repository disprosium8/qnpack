"""Live local Clifford backend. The caller owns the clock, RNG and formalism."""

from concurrent.futures import Future
from math import isclose

import netsquid as ns

from .native import _emit_program, make_processor
from .program import OPCODES
from .state import RawObservation, StateCapabilities, StateReceipt, StateRequest, StateSessionSpec


def _require_stab():
    if ns.get_qstate_formalism() != ns.QFormalism.STAB:
        raise ValueError("Runner must select NetSquid STAB before opening or using a session")


class NetSquidStabBackend:
    def capabilities(self) -> StateCapabilities:
        return StateCapabilities("netsquid_stab", OPCODES, frozenset({
            "pauli1", "pauli2", "flip", "netsquid_stab_t1t2_pauli",
        }))

    def validate(self, spec: StateSessionSpec) -> None:
        _require_stab()

    def open(self, spec: StateSessionSpec):
        self.validate(spec)
        return _Session(spec)


class _Session:
    def __init__(self, spec):
        self._spec = spec
        self._qpus = {q.qpu_id: q for q in spec.qpus}
        self._processors = {
            q.qpu_id: make_processor(f"{spec.session_id}-{q.qpu_id}", q.num_positions, q.profile)
            for q in spec.qpus
        }
        self._seen = {}
        self._program_ids = set()
        self._active = {}
        self._closed = False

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
        if request.sequence != len(self._seen) or request.profile != qpu.profile:
            raise ValueError("Invalid sequence or physical model")
        if program.program_id in self._program_ids:
            raise ValueError("Program already submitted under another sequence")
        if program.template.requires_bell_pairs:
            raise ValueError("Unsupported Bell pair handoff")
        if qid in self._active or processor.busy:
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
            del self._active[qid]
            try:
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

        try:
            processor.set_program_done_callback(finish)
            processor.set_program_fail_callback(
                lambda: finish(processor.fail_exception or RuntimeError("Native program failed")))
            processor.execute_program(native, qubit_mapping=mapping, error_on_fail=False)
        except Exception as exc:
            finish(exc)
        return pending

    def close(self, reason: str) -> None:
        if self._active:
            raise RuntimeError("Drain active programs before closing")
        if not self._closed:
            self._closed = True
            for processor in self._processors.values():
                processor.reset()
            self._seen.clear()
            self._program_ids.clear()
