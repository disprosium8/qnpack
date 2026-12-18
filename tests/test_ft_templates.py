"""Check ordered physical templates without loading a simulation backend."""

import pytest

from qnpack.ft.codes.surface_code import (
    AncillaCorridorLayout, DistributedSurgeryLayout, SurfaceCodeLayout,
)
from qnpack.ft.codes.surface_code.templates import (
    corridor_round, initialize, logical_pauli, measure_data, node_round,
    patch_round, prepare_plus,
)
from qnpack.ft.execution import Instruction


def test_patch_emission_order_and_control_direction():
    layout = SurfaceCodeLayout(3)
    program = patch_round(layout)
    assert program.num_positions == 17
    assert program.idle_padding is False
    assert program.instructions[:8] == tuple(
        Instruction(op, (q,)) for q in range(9, 13) for op in ("init", "h")
    )
    assert program.output_keys == ("X_0", "X_1", "X_2", "X_3", "Z_0", "Z_1", "Z_2", "Z_3")
    layers = [layer for layer in program.layers if layer[0].opcode == "cnot"]
    assert len(layers) == 8
    assert [op.operands for op in layers[0]] == [(9, 1), (10, 0), (11, 4), (12, 6)]
    assert [op.operands for op in layers[4]] == [(0, 13), (1, 14), (3, 15), (5, 16)]
    assert program.instructions[20:24] == (
        Instruction("h", (9,)), Instruction("measure", (9,), "X_0"),
        Instruction("h", (10,)), Instruction("measure", (10,), "X_1"),
    )
    _check_padding(patch_round(layout, idle_padding=True), program, range(layout.num_data_qubits))


def _check_padding(padded, unpadded, data):
    data = set(data)
    assert padded.idle_padding is True and unpadded.idle_padding is False
    assert tuple(i for i in padded.instructions if i.opcode != "idle") == unpadded.instructions
    for layer in padded.layers:
        if layer[0].opcode == "cnot":
            active = {q for i in layer if i.opcode == "cnot" for q in i.operands}
            padding = tuple(Instruction("idle", (q,)) for q in sorted(data - active))
            assert layer == tuple(i for i in layer if i.opcode == "cnot") + padding


@pytest.mark.parametrize("phase", ["idle", "zz_merge", "xx_merge"])
def test_corridor_round_observes_each_active_check(phase):
    layout = AncillaCorridorLayout(5)
    program = corridor_round(layout, phase, idle_padding=True)
    checks = layout.active_stabilizers(phase)
    assert program.output_keys == tuple(
        s.name for basis in ("X", "Z") for s in checks if s.stab_type == basis
    )
    _check_padding(program, corridor_round(layout, phase), range(layout.num_data_qubits))


@pytest.mark.parametrize("mode", ["straight", "staggered"])
@pytest.mark.parametrize("node", ["a", "b"])
def test_node_round_preserves_loaded_bell_halves_and_measures_each_seam(mode, node):
    layout = DistributedSurgeryLayout(5, seam_mode=mode)
    program = node_round(layout, node, "xx_merge", idle_padding=True)
    local = node_round(layout, node, "xx_merge", include_seam=False)
    comm = set(layout.comm_positions_a if node == "a" else layout.comm_positions_b)
    assert not any(comm.intersection(i.operands) for i in local.instructions)
    assert not any(i.opcode == "init" and i.operands[0] in comm for i in program.instructions)
    assert set(program.output_keys) - set(local.output_keys) == {
        s.name for s in layout.xx_seam_stabilizers
    }
    for s in layout.xx_seam_stabilizers:
        q, data = (s.comm_pos_a, s.data_a) if node == "a" else (s.comm_pos_b, s.data_b)
        uses = [i for i in program.instructions if q in i.operands]
        expected = [Instruction("cnot", (q, d) if s.stab_type == "X" else (d, q)) for d in data]
        if s.stab_type == "X":
            expected.append(Instruction("h", (q,)))
        assert uses == [*expected, Instruction("measure", (q,), s.name)]
    _check_padding(program, node_round(layout, node, "xx_merge"),
                   layout.active_data_positions(node, "xx_merge"))


def test_helpers_preserve_support_and_local_output_indices():
    assert initialize(3).instructions == tuple(Instruction("init", (q,)) for q in range(3))
    positions = (4, 7)
    for template, opcode in (
        (initialize(10, positions), "init"),
        (prepare_plus(10, positions), "h"),
        (logical_pauli(10, positions, "X"), "x"),
        (logical_pauli(10, positions, "Z"), "z"),
    ):
        assert template.instructions == tuple(Instruction(opcode, (q,)) for q in positions)
        assert template.idle_padding is None
    assert measure_data(10, positions).output_keys == ("d0", "d1")
    assert measure_data(10, positions, "X", key_prefix="ancilla_d").instructions == (
        Instruction("h", (4,)), Instruction("measure", (4,), "ancilla_d0"),
        Instruction("h", (7,)), Instruction("measure", (7,), "ancilla_d1"),
    )


def test_reject_unknown_or_empty_operations():
    with pytest.raises(ValueError, match="node"):
        node_round(DistributedSurgeryLayout(3), "c", "idle")
    with pytest.raises(ValueError, match="pauli"):
        logical_pauli(3, [1], "Y")
    with pytest.raises(ValueError, match="basis"):
        measure_data(3, [0], "Y")
    with pytest.raises(ValueError):
        measure_data(3, [])
