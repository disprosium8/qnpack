"""Immutable, position-local instructions for the initial Clifford execution path."""

from dataclasses import dataclass

OPCODES = frozenset({"init", "h", "x", "z", "cnot", "measure", "idle"})


@dataclass(frozen=True, slots=True)
class Instruction:
    opcode: str
    operands: tuple[int, ...]
    output_key: str | None = None

    def __post_init__(self):
        if self.opcode not in OPCODES:
            raise ValueError(f"Unsupported instruction {self.opcode!r}")
        arity = 2 if self.opcode == "cnot" else 1
        if (not isinstance(self.operands, tuple) or len(self.operands) != arity
                or any(type(q) is not int or q < 0 for q in self.operands)
                or len(set(self.operands)) != arity):
            raise ValueError(f"Invalid operands for {self.opcode}: {self.operands!r}")
        if self.opcode == "measure":
            if not isinstance(self.output_key, str) or not self.output_key or self.output_key == "last":
                raise ValueError("Measurement requires a nonempty output key other than 'last'")
        elif self.output_key is not None:
            raise ValueError("Only measurements can declare outputs")


@dataclass(frozen=True, slots=True)
class ProgramTemplate:
    """One parallel batch. Layers describe grouping and do not insert barriers.

    Flattening preserves emission order. Disjoint operations may overlap across
    layers. End the template at a synchronization or external feedback boundary.
    """

    template_id: str
    num_positions: int
    layers: tuple[tuple[Instruction, ...], ...]
    idle_padding: bool | None = None
    requires_bell_pairs: bool = False

    def __post_init__(self):
        if not isinstance(self.template_id, str) or not self.template_id:
            raise ValueError("Missing template ID")
        if type(self.num_positions) is not int or self.num_positions < 1:
            raise ValueError("Invalid template width")
        if self.idle_padding is not None and type(self.idle_padding) is not bool:
            raise ValueError("Invalid idle padding policy")
        if type(self.requires_bell_pairs) is not bool:
            raise ValueError("Invalid Bell pair requirement")
        if not isinstance(self.layers, tuple) or not self.layers:
            raise ValueError("Expected a nonempty tuple of layers")
        keys = set()
        for layer in self.layers:
            if not isinstance(layer, tuple) or not layer:
                raise ValueError("Expected a nonempty tuple of instructions")
            used = set()
            for op in layer:
                if not isinstance(op, Instruction):
                    raise TypeError("Expected Instruction")
                if max(op.operands) >= self.num_positions:
                    raise ValueError("Local position outside template")
                if used.intersection(op.operands):
                    raise ValueError("Conflicting operands within layer")
                used.update(op.operands)
                if op.output_key is not None:
                    if op.output_key in keys:
                        raise ValueError(f"Duplicate measurement key {op.output_key!r}")
                    keys.add(op.output_key)

    @property
    def instructions(self) -> tuple[Instruction, ...]:
        return tuple(op for layer in self.layers for op in layer)

    @property
    def output_keys(self) -> tuple[str, ...]:
        return tuple(op.output_key for op in self.instructions if op.output_key is not None)


def instruction_durations(profile):
    """Nanoseconds per physical instruction, shared by the binder and processor."""
    return {
        "init": profile.dur_init_ns,
        "h": profile.dur_h_ns,
        "x": profile.dur_1q_ns,
        "z": profile.dur_1q_ns,
        "cnot": profile.dur_cnot_ns,
        "idle": profile.dur_cnot_ns,
        "measure": profile.dur_meas_ns,
    }
