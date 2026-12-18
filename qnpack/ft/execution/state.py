"""Local I18 contract. No simulator objects occur in plans, actions or receipts."""

from concurrent.futures import Future
from dataclasses import dataclass
from typing import Protocol

from qnpack.ft.hardware import PhysicalProfile

from .program import ProgramTemplate


@dataclass(frozen=True, slots=True)
class QpuSpec:
    qpu_id: int
    num_positions: int
    profile: PhysicalProfile
    # None selects abstract local connectivity. Edges are ordered control/target.
    couplings: frozenset[tuple[int, int]] | None = None
    # Only for the legacy noiseless corridor experiment.
    untimed_reference: bool = False

    def __post_init__(self):
        if type(self.qpu_id) is not int or self.qpu_id <= 0:
            raise ValueError("Expected positive QPU ID")
        if type(self.num_positions) is not int or self.num_positions < 1:
            raise ValueError("Expected positive processor capacity")
        if not isinstance(self.profile, PhysicalProfile):
            raise TypeError("Missing physical profile")
        if type(self.untimed_reference) is not bool:
            raise ValueError("Expected a boolean untimed_reference flag")
        if self.untimed_reference and self.profile != PhysicalProfile(
            dur_init_ns=0, dur_h_ns=0, dur_1q_ns=0, dur_cnot_ns=0, dur_meas_ns=0,
        ):
            raise ValueError("Untimed reference requires zero durations, no noise and no padding")
        if self.couplings is not None:
            if not isinstance(self.couplings, frozenset):
                raise TypeError("Couplings must be a frozenset")
            for a, b in self.couplings:
                if a == b or any(type(q) is not int or not 0 <= q < self.num_positions for q in (a, b)):
                    raise ValueError("Invalid local coupling")


@dataclass(frozen=True, slots=True)
class StateSessionSpec:
    run_id: str
    session_id: str
    qpus: tuple[QpuSpec, ...]

    def __post_init__(self):
        if not all(isinstance(k, str) and k for k in (self.run_id, self.session_id)):
            raise ValueError("Missing run or session ID")
        if not isinstance(self.qpus, tuple) or not self.qpus:
            raise ValueError("Missing QPUs")
        if len({q.qpu_id for q in self.qpus}) != len(self.qpus):
            raise ValueError("Duplicate QPU ID")


@dataclass(frozen=True, slots=True)
class PositionBinding:
    qpu_id: int
    position: int
    lease_id: str
    epoch: int

    def __post_init__(self):
        if type(self.qpu_id) is not int or self.qpu_id <= 0:
            raise ValueError("Invalid QPU ID")
        if type(self.position) is not int or self.position < 0:
            raise ValueError("Invalid position")
        if (not isinstance(self.lease_id, str) or not self.lease_id
                or type(self.epoch) is not int or self.epoch < 0):
            raise ValueError("Invalid lease identity or epoch")


@dataclass(frozen=True, slots=True)
class ProgramRequest:
    run_id: str
    op_id: str
    program_id: str
    qpu_id: int
    template: ProgramTemplate
    # Indexed by local position, not by hardware address.
    binding: tuple[PositionBinding, ...]

    def __post_init__(self):
        if not all(isinstance(k, str) and k for k in (self.run_id, self.op_id, self.program_id)):
            raise ValueError("Missing program identity")
        if type(self.qpu_id) is not int or self.qpu_id <= 0:
            raise ValueError("Invalid QPU ID")
        if not isinstance(self.template, ProgramTemplate):
            raise TypeError("Missing program template")
        if (not isinstance(self.binding, tuple) or len(self.binding) != self.template.num_positions
                or not all(isinstance(b, PositionBinding) for b in self.binding)):
            raise ValueError("Expected one binding per local position")
        if any(b.qpu_id != self.qpu_id for b in self.binding):
            raise ValueError("A local program cannot span QPUs")
        if len({b.position for b in self.binding}) != len(self.binding):
            raise ValueError("Aliased physical positions")


@dataclass(frozen=True, slots=True)
class MemoryRef:
    binding: PositionBinding
    lifetime: int


@dataclass(frozen=True, slots=True)
class StateAction:
    event_id: str
    opcode: str
    operands: tuple[MemoryRef, ...]
    start_ns: float
    end_ns: float
    measurement_id: str | None


@dataclass(frozen=True, slots=True)
class StateRequest:
    session_id: str
    sequence: int
    program: ProgramRequest
    profile: PhysicalProfile
    actions: tuple[StateAction, ...]


@dataclass(frozen=True, slots=True)
class RawObservation:
    event_id: str
    measurement_id: str
    measured_ns: float
    value: int
    basis: str = "Z"  # X readout is H followed by physical Z measurement.


@dataclass(frozen=True, slots=True)
class StateReceipt:
    run_id: str
    session_id: str
    sequence: int
    completed: tuple[str, ...]
    records: tuple[RawObservation, ...]


@dataclass(frozen=True, slots=True)
class StateCapabilities:
    backend_id: str
    operations: frozenset[str]
    channels: frozenset[str]
    execution: str = "live"


class StateSession(Protocol):
    """Internal dispatch endpoint. Only the execution service issues requests."""

    def submit(self, request: StateRequest) -> Future[StateReceipt]: ...
    def close(self, reason: str) -> None: ...


class QuantumStateBackend(Protocol):
    def capabilities(self) -> StateCapabilities: ...
    def validate(self, spec: StateSessionSpec) -> None: ...
    def open(self, spec: StateSessionSpec) -> StateSession: ...


@dataclass(frozen=True, slots=True)
class ProgramResult:
    run_id: str
    op_id: str
    program_id: str
    started_ns: float
    finished_ns: float
    touched: tuple[PositionBinding, ...]
    records: tuple[RawObservation, ...]
