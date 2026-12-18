"""P1.5.0 reference for the original DQC parameters and topology paths."""

from pathlib import Path

import pytest
from netsquid.components.instructions import INSTR_CNOT, INSTR_H
from netsquid.components.models.qerrormodels import DepolarNoiseModel
from netsquid.qubits.qformalism import QFormalism

from qnpack.common.config import Config
from qnpack.dqc import config
from qnpack.dqc.frontends.util import COMM_REGION_SIZE, DATA_REGION_START
from qnpack.dqc.network.topology import create_qpu_nodes, load_topology
from qnpack.ft.codes.surface_code import AncillaCorridorLayout, SurfaceCodeLayout
from qnpack.ft.hardware import resolve_profile


DQC_DIR = Path(__file__).resolve().parents[1] / "qnpack" / "dqc"


@pytest.fixture
def legacy():
    return Config(DQC_DIR / "parameters.yml")


def test_legacy_defaults(legacy):
    assert config.resolve_formalism(legacy) == QFormalism.KET
    assert legacy.entanglement.method == "bsm" and not legacy.epr_factory.enabled
    assert (legacy.qpu.num_qpu_nodes, legacy.qpu.qubits) == (3, 22)
    assert legacy.memory.noise_model == "T1T2NoiseModel"
    names, points = config.build_sweep(legacy, {}, {})
    assert names == [
        "two_q_depolar_prob", "one_q_depolar_prob", "emission_fidelity",
        "collection_efficiency", "T1", "T2", "one_q_gate_duration",
        "two_q_gate_duration", "photon_loss", "init_photon_loss", "fiber_depolar_rate",
    ]
    # PyYAML reads the file's 1e15 literals as strings. DQC converts at construction.
    point, = points
    assert tuple(map(float, point)) == (0, 0, 1, 1, 1e15, 1e15, 5000, 10700, 0, 0, 0)


def test_legacy_sweep_precedence_and_cartesian_order(legacy):
    varying = {"two_q_depolar_prob": [.02, 0], "photon_loss": [0, .2]}
    fixed = {"two_q_depolar_prob": .3, "one_q_gate_duration": 0, "T2": 60000}
    names, points = config.build_sweep(legacy, varying, fixed)
    snapshots = []
    for point in points:
        config.apply_params(legacy, dict(zip(names, point, strict=True)))
        snapshots.append((legacy.qpu.two_q_depolar_prob, legacy.channel.photon_loss))
        assert legacy.gate_durations.one_q_gate_duration == 0
        assert legacy.gate_durations.two_q_gate_duration == 10700
        assert (float(legacy.memory.T1), legacy.memory.T2) == (1e15, 60000)
    assert snapshots == [(.02, 0), (.02, .2), (0, 0), (0, .2)]


@pytest.mark.parametrize("reverse", [False, True])
def test_topology_ids_roles_and_capacity(legacy, reverse):
    topology = load_topology(legacy.topology.file, DQC_DIR)
    if reverse:
        topology[0]["nodes"].reverse()
    nodes, info = create_qpu_nodes(legacy, topology, legacy.channel.fiber_depolar_rate)
    assert {label: entry["qpu_id"] for label, entry in info.items()} == {
        "LBNL-A": 1, "LBNL-B": 2, "LBNL-C": 3,
    }
    assert len(nodes) == 3
    assert COMM_REGION_SIZE == DATA_REGION_START == 20
    assert config.auto_derive_measure_qubits(info) == {
        qid: list(range(20, 40)) for qid in (1, 2, 3)
    }
    for entry in info.values():
        qid = entry["qpu_id"]
        node = nodes[qid - 1]
        assert node.name == f"QPU_{qid}"
        assert node.qmemory.num_positions == entry["num_qubits"] == 40
        assert {q["id"]: (q["local_index"], q["type"]) for q in entry["qubits"]} == {
            i + 1: (i, "communication" if i < 20 else "data") for i in range(40)
        }
        # Legacy hardware retains the long finite times on both roles.
        for pos in (0, 20):
            props = node.qmemory.mem_positions[pos].models["noise_model"].properties
            assert (props["T1"], props["T2"]) == (1e15, 1e15)

    patch = SurfaceCodeLayout(3).total_qubits
    corridor = AncillaCorridorLayout(3, gap=0).total_qubits
    assert (patch, corridor, corridor + patch) == (17, 57, 74)
    assert patch <= len(config.auto_derive_measure_qubits(info)[1]) < corridor


def test_topology_local_index_comes_from_qubit_id(legacy):
    topology = load_topology(legacy.topology.file, DQC_DIR)
    qnode = next(n for n in topology[0]["nodes"] if n["id"] == "LBNL-A")
    qubits = qnode["qubitSettings"]["qubits"]
    # Move a communication slot into the data region and reorder the JSON.
    # This checks the builder's map only. Legacy frontends assume fixed regions.
    for q in qubits:
        if q["ID"] == "1":
            q["type"] = "data"
        elif q["ID"] == "40":
            q["type"] = "communication"
    qubits.reverse()
    _, info = create_qpu_nodes(legacy, topology, legacy.channel.fiber_depolar_rate)
    roles = {q["local_index"]: q["type"] for q in info["LBNL-A"]["qubits"]}
    assert {i for i, role in roles.items() if role == "communication"} == {*range(1, 20), 39}
    assert config.auto_derive_measure_qubits(info)[1] == [0, *range(20, 39)]


def test_dqc_fields_are_not_the_standalone_ft_schema(legacy):
    """Reproduce §2.2. The experiment resolver cannot adapt a DQC config."""
    legacy.qpu.update(one_q_depolar_prob=.01, two_q_depolar_prob=.02)
    legacy.gate_durations.update(one_q_gate_duration=1100, two_q_gate_duration=2200)
    topology = load_topology(legacy.topology.file, DQC_DIR)
    nodes, _ = create_qpu_nodes(legacy, topology, legacy.channel.fiber_depolar_rate)
    instructions = {g.instruction: g for g in nodes[0].qmemory.get_physical_instructions()}
    for gate, rate, duration in ((INSTR_H, .01, 1100), (INSTR_CNOT, .02, 2200)):
        physical = instructions[gate]
        assert physical.duration == duration
        noise = physical.quantum_noise_model
        assert isinstance(noise, DepolarNoiseModel)
        assert noise.properties["time_independent"]
        assert noise.properties["depolar_rate"] == rate

    # Passing the same raw keys to the standalone resolver loses the overrides.
    # Keep this call out of DQC. Its depolarization convention is also different.
    experiment = resolve_profile(legacy._munch)
    assert (experiment.p_1q, experiment.p_2q) == (0, 0)
    assert (experiment.dur_1q_ns, experiment.dur_cnot_ns) == (5000, 10700)
    assert (experiment.t1_ns, experiment.t2_ns) == (0, 0)


class _DiscardCountedAsZero(AssertionError):
    """Known §18 reporting defect, independent of hardware construction."""


@pytest.mark.xfail(strict=True, raises=_DiscardCountedAsZero, reason="§18 discarded shot enters histogram")
def test_timeout_is_not_a_measurement(legacy, monkeypatch, tmp_path):
    """Reproduce §2.2 with a synthetic worker batch. No simulation runs."""
    import netsquid as ns
    from qnpack.dqc import simulation

    sim = simulation.DQCSimulation.__new__(simulation.DQCSimulation)
    sim.cfg, sim.base_dir, sim.output_dir = legacy, DQC_DIR, tmp_path
    sim.varying_params, sim.fixed_params, sim._topology_file = {}, {}, None
    row = {"run": 0, "a": 1, "b": 1, "bitstring": "11"}
    success = (row, ["a", "b"], 2, None, None)

    def batch(jobs, max_workers, total_runs, strip_none=True):
        assert total_runs == len(list(jobs)) == 2
        return [success] if strip_none else [success, None]

    monkeypatch.setattr(sim, "_execute_jobs", batch)
    monkeypatch.setattr(simulation.results_util, "write_csv", lambda *args: None)
    previous = ns.get_qstate_formalism()
    try:
        assert sim.start_from_labeled({}, num_runs=2) == [row]
        result, = sim.start(num_runs=2)
    finally:
        ns.set_qstate_formalism(previous)
    if result["counts"] == {"11": 1, "00": 1}:
        raise _DiscardCountedAsZero("The discarded worker result became a physical 00")
    assert result["counts"] == {"11": 1}
