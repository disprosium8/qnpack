"""Physical DQC frontend baselines for the partitioned FT fixtures, without shots."""

from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from qnpack.dqc.frontends import load_frontend
from qnpack.dqc.labeling import label_and_build_maps


DQC_DIR = Path(__file__).resolve().parents[1] / "qnpack" / "dqc"


def _parse(config, pairs):
    frontend, _ = load_frontend(config, base_dir=DQC_DIR)
    # Use the physical topology shape. Omitting it moves tket data to position 1.
    raw = frontend.parse(qpu_info={q: {"num_qubits": 40} for q in (1, 2)})
    assert {q for q, seq in raw.items() if seq} == {1, 2}
    commands, maps = label_and_build_maps(raw)
    labels = set(range(pairs))
    if config.mode == "cisco":
        ent = labels
        ends = {f"msg_exchange_{i}" for i in range(2 * pairs)}
    else:
        ent = {f"ent_{i}" for i in labels}
        ends = labels
    assert maps["entanglement_gen_labels"] == ent
    assert maps["start_qpus"] == {i: {1, 2} for i in labels | ent}
    assert maps["end_qpus"] == {i: {1, 2} for i in ends}
    return frontend, [c for seq in raw.values() for c in seq], commands


@pytest.mark.parametrize("source,pairs,cx,positive,negative", [
    ("test_ghz.qasm", 1, 6, 0, 0),
    ("grover4_1iter_2qpu_2comp_2comm.qasm", 16, 44, 16, 14),
    ("grover4_2comp_2comm.qasm", 48, 132, 48, 42),
])
def test_cisco_physical_frontend(source, pairs, cx, positive, negative):
    config = SimpleNamespace(mode="cisco", qasm_file=f"qasm/{source}")
    frontend, raw, commands = _parse(config, pairs)
    assert not frontend.needs_datacollector
    counts = Counter(c.get("gate", c["op"]) for c in raw)
    assert counts["cx"] == cx
    assert counts["entanglement_gen"] == counts["measure"] == counts["reset"] == 2 * pairs
    assert Counter(c["gate"] for c in raw if c["op"] == "if_gate") == {"x": pairs, "z": pairs}
    angles = Counter(c["params"][0] for c in raw if c.get("gate") == "rz")
    assert (angles[0.125], angles[-0.125]) == (positive, negative)

    for seq in commands.values():
        indices = [c["global_idx"] for c in seq]
        assert indices == sorted(set(indices))
    outputs = {
        c["final_key"]: (q, c["qubit"])
        for q, seq in commands.items() for c in seq if c["op"] == "measure_final"
    }
    assert counts["measure_final"] == len(outputs) == frontend.num_output_bits
    if source == "test_ghz.qasm":
        assert frontend.get_col_names() == [f"c_{i}" for i in range(6)]
        assert [outputs[k] for k in frontend.get_col_names()] == [
            (1, 21), (1, 22), (1, 20), (2, 21), (2, 22), (2, 20)]
        return
    assert frontend.get_col_names() == ["m_3", "m_2", "m_1", "m_0"]
    assert [outputs[k] for k in frontend.get_col_names()] == [
        (2, 20), (2, 21), (1, 20), (1, 21)]

    # Grover lines 40–73. The first register is reused while pair 1 is live.
    left, right = ({c["global_idx"]: c for c in commands[q]} for q in (1, 2))
    for side in (left, right):
        assert [(side[i]["entanglement_label"], side[i]["qubit"]) for i in (21, 23, 44)] == [
            (0, 0), (1, 1), (2, 0)]
    assert left[22]["qubits"] == [20, 0]
    assert left[35]["clbit"] == left[46]["clbit"] == "_clbit_comm_qubit1_1"
    assert left[36]["gate"] == left[47]["gate"] == right[43]["gate"] == "reset"
    for write, i, sender, receiver, label, gate, target in (
        (35, 37, left, right, 0, "x", 0),
        (41, 42, right, left, pairs, "z", 20),
        (46, 48, left, right, 1, "x", 0),
    ):
        assert sender[i]["label"] == receiver[i]["label"] == f"msg_exchange_{label}"
        correction = receiver[i]["if_gate"]
        assert correction["clbit"] == sender[i]["clbit"] == sender[write]["clbit"]
        assert (correction["gate"], correction["qubit"]) == (gate, target)
    assert right[38]["qubits"] == [0, 21]
    assert right[39]["params"] == [-0.125]
    assert right[40]["gate"] == "h"
    assert right[41]["clbit"] == "_clbit_comm_qubit2_1"


@pytest.mark.parametrize("source,pairs,total,cz,link_uses,angles", [
    ("ghz_6q_2qpu.txt", 1, 25, 5, 1, 0),
    ("grover_4_2qpu.txt", 18, 427, 84, 60, 90),
])
def test_tket_physical_frontend(source, pairs, total, cz, link_uses, angles):
    config = SimpleNamespace(mode="tket", dist_commands_file=f"commands/{source}")
    frontend, raw, commands = _parse(config, pairs)
    assert frontend.needs_datacollector
    assert frontend.get_measure_qubits() is None
    # Each source start and end produces two endpoint commands.
    counts = Counter(c["op"] for c in raw)
    assert len(raw) == total + 2 * pairs
    for op in ("ejpp_start", "ejpp_start_link", "ejpp_end", "ejpp_end_link"):
        assert counts[op] == pairs
    phases = [c for c in raw if c["op"] == "cu1"]
    assert len(phases) == cz
    assert all(c["params"] == [1.0] for c in phases)
    assert sum(min(c["qubits"]) < 20 for c in phases) == link_uses
    assert sum(c["params"][0] * 8 % 2 == 1 for c in raw if c["op"] == "rz") == angles

    # GHZ operands imply 1+5 despite its 3+3 header. Grover uses the external
    # measurement order from tests/configs/parameters_factory_enabled.yml.
    if source == "ghz_6q_2qpu.txt":
        measure = {1: [20], 2: [20, 21, 22, 23, 24]}
        assert phases[-1]["qubits"] == [0, 24]
    else:
        measure = {1: [21, 20], 2: [21, 20]}
    for q, positions in measure.items():
        data = {p for c in commands[q] for p in c.get("qubits", []) if p >= 20}
        assert data == set(positions)
    columns = frontend.get_col_names(frontend.get_measure_qubits({"measure_qubits": measure}))
    assert columns == [f"QPU_{q}_q{p}" for q, positions in measure.items() for p in positions]

    if source == "grover_4_2qpu.txt":
        # A/B/C start at source IDs 8/22/39. B/C/A end at 61/69/78.
        # The labeler numbers starts and ends independently by data QPU.
        for q in (1, 2):
            events = [c for c in commands[q] if c["op"].startswith("ejpp_")][:6]
            assert [c["start_label"] for c in events[:3]] == [0, 12, 1]
            assert [c["end_label"] for c in events[3:]] == [12, 0, 1]
            assert [c["data_qpu_id"] for c in events] == [1, 2, 1, 2, 1, 1]
            assert [c["link_qubit_idx"] for c in events] == [0, 0, 1, 0, 1, 0]
            assert [c["data_qubit"] for c in events if c["data_qpu_id"] == q] == (
                [20, 21, 21, 20] if q == 1 else [20, 20])
            # B has two uses on QPU 1. A and C interleave on QPU 2.
            prefix = commands[q][:commands[q].index(events[-1])]
            uses = [c["qubits"] for c in prefix if c["op"] == "cu1" and min(c["qubits"]) < 20]
            assert uses == ([[21, 0]] * 2 if q == 1 else [
                [20, 0], [20, 0], [21, 1], [21, 1], [21, 0], [21, 1], [21, 1], [21, 0]])
