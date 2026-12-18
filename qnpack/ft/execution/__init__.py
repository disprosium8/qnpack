"""Physical execution contracts. Import the native NetSquid adapter explicitly."""

from .program import Instruction, ProgramTemplate
from .service import QpuExecutionService
from .state import (
    MemoryRef, PositionBinding, ProgramRequest, ProgramResult, QpuSpec, QuantumStateBackend,
    RawObservation, StateAction, StateCapabilities, StateReceipt, StateRequest,
    StateSession, StateSessionSpec,
)

__all__ = [
    "Instruction", "MemoryRef", "PositionBinding", "ProgramRequest", "ProgramResult",
    "ProgramTemplate", "QpuExecutionService", "QpuSpec", "QuantumStateBackend",
    "RawObservation", "StateAction", "StateCapabilities", "StateReceipt", "StateRequest",
    "StateSession", "StateSessionSpec",
]
