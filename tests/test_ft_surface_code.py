"""Public surface-code contracts without a simulator or experiment checkout."""

from itertools import product
import subprocess
import sys

import pytest

from qnpack.ft.codes import surface_code as sc


def test_import_without_simulators(tmp_path):
    # Use the same installed or source package as this test, in a fresh process.
    from pathlib import Path

    root = Path(sc.__file__).resolve().parents[4]
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
class RejectBackend:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'lib', 'stim_sim', 'netsquid', 'stim', 'pymatching', 'pydynaa'}:
            raise AssertionError(fullname)
sys.meta_path.insert(0, RejectBackend())
from qnpack.ft.codes.surface_code import AncillaCorridorLayout, CorridorCNOT
from qnpack.ft.codes.surface_code.templates import corridor_round
from qnpack.ft.execution import QpuExecutionService
assert CorridorCNOT(AncillaCorridorLayout(3)).layout.total_qubits == 57
assert corridor_round(AncillaCorridorLayout(3), "xx_merge").output_keys
""", str(root)], check=True, cwd=tmp_path)


def test_conflicts_use_first_available_layer_in_input_order():
    pairs = [(3, 1), (1, 2), (2, 0), (0, 3), (3, 1)]
    assert sc.partition_conflict_free([]) == []
    assert sc.partition_conflict_free(pairs) == [
        [(3, 1), (2, 0)], [(1, 2), (0, 3)], [(3, 1)],
    ]


@pytest.mark.parametrize("d,positions", [(3, 57), (5, 157)])
def test_merge_checks_multiply_to_joint_logical_operators(d, positions):
    assert sc.SurfaceCodeLayout(d).total_qubits == 2 * d * d - 1
    layout = sc.AncillaCorridorLayout(d)
    assert layout.total_qubits == positions
    for axis, names, support, other in (
        ("Z", layout.zz_parity_support(), layout.logical_z_support, "control"),
        ("X", layout.xx_parity_support(), layout.logical_x_support, "target"),
    ):
        qubits = set()
        for name in names:
            check = layout.get_stabilizer_by_name(name)
            assert check.stab_type == axis
            qubits.symmetric_difference_update(check.data_qubits)
        assert qubits == set(support("ancilla")) ^ set(support(other))


@pytest.mark.parametrize("mode,d,sizes", [
    ("straight", 3, (40, 20, 3)), ("staggered", 3, (43, 22, 5)),
    ("straight", 5, (108, 54, 5)), ("staggered", 5, (114, 58, 9)),
])
def test_distributed_seam_positions(mode, d, sizes):
    layout = sc.DistributedSurgeryLayout(d, seam_mode=mode)
    assert (layout.num_qubits_a, layout.num_qubits_b, layout.num_comm_qubits) == sizes
    assert [s.comm_pos_a for s in layout.xx_seam_stabilizers] == layout.comm_positions_a
    assert [s.comm_pos_b for s in layout.xx_seam_stabilizers] == layout.comm_positions_b
    assert set(layout.comm_positions_a).isdisjoint(layout.staggered_data_positions_a)


def test_corridor_byproducts():
    layout = sc.AncillaCorridorLayout(3)
    for zz, xx, ancilla in product((0, 1), repeat=3):
        gate = sc.CorridorCNOT(layout)
        gate.begin_zz_merge()
        gate.record_zz_round({layout.zz_parity_support()[0]: zz})
        assert gate.end_zz_merge() == zz
        gate.begin_xx_merge()
        gate.record_xx_round({layout.xx_parity_support()[0]: xx})
        assert gate.end_xx_merge() == xx
        gate.set_ancilla_readout(ancilla)
        assert gate.byproduct() == (bool(xx), bool(zz ^ ancilla))
