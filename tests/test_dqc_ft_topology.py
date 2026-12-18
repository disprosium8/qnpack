"""V50. The larger local STAB topology changes data capacity only."""

from pathlib import Path

import netsquid as ns
import pytest

from qnpack.common.config import Config
from qnpack.dqc.hardware import make_stab_processor
from qnpack.dqc.network import build_network, load_topology
from qnpack.ft.codes.surface_code import AncillaCorridorLayout, SurfaceCodeLayout


TEST_DIR = Path(__file__).resolve().parent
DQC_DIR = TEST_DIR.parent / "qnpack" / "dqc"
FT_TOPOLOGY = "topology/topology_ft_100d_20c.json"
ROLES = ("communication",) * 20 + ("data",) * 100


def test_ft_topology_preserves_v2_nodes_channels_and_existing_qubits():
    original, = load_topology("topology/topology_v2.json", DQC_DIR)
    graph, = load_topology(FT_TOPOLOGY, DQC_DIR)
    nodes = graph["nodes"]
    assert graph["num_nodes"] == len(nodes) == 6
    assert graph["num_channels"] == sum(len(n["channels"]) for n in nodes) == 48
    assert graph["num_qubits"] == sum(n["nu_q"] for n in nodes) == 360
    assert graph["edges"] == original["edges"]
    for node, old in zip(nodes, original["nodes"], strict=True):
        assert node["nu_c"] == len(node["channels"])
        if old["systemSettings"]["type"] == "BSMNode":
            assert node == old
            continue
        settings = node["qubitSettings"]
        assert node == dict(old, nu_q=120, qubitSettings=settings)
        before = old["qubitSettings"]
        qubits = settings["qubits"]
        ids = [str(i) for i in range(1, 121)]
        assert [q["ID"] for q in qubits] == ids
        assert tuple(q["type"] for q in qubits) == ROLES
        assert qubits[:40] == before["qubits"]
        assert qubits[40:] == [dict(qubits[39], ID=i) for i in ids[40:]]
        # These are descriptive interface pairs, not a STAB connectivity mask.
        assert settings["operations"] == {
            "oneQubitGates": [{"gate": "rot_x", "qubits": ids}],
            "twoQubitGates": before["operations"]["twoQubitGates"],
        }


@pytest.fixture
def stab():
    formalism = ns.get_qstate_formalism()
    rng = ns.get_random_state().get_state()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    ns.set_random_state(seed=731)
    yield
    ns.sim_reset()
    ns.set_qstate_formalism(formalism)
    ns.get_random_state().set_state(rng)


def _endpoints(net):
    return {
        (node.name, key): port.connected_port.component.name if port.is_connected else None
        for node in net.nodes.values() for key, port in node.ports.items()
    }


def test_ft_topology_builds_three_larger_processors_with_v2_wiring(stab):
    cfg = Config(TEST_DIR / "configs/hardware_profiles.yml")
    baseline, *_, original_bsms = build_network(
        cfg, load_topology(cfg.topology.file, DQC_DIR), processor_factory=make_stab_processor,
    )
    net, qpus, bsms, _, info, bsm_info = build_network(
        cfg, load_topology(FT_TOPOLOGY, DQC_DIR), processor_factory=make_stab_processor,
    )
    assert net.q_switch is not None and net.c_switch is not None
    assert _endpoints(net) == _endpoints(baseline)
    assert bsm_info == original_bsms
    assert len(qpus) == len(bsms) == 3
    entries = net.hardware_inventory.nodes
    assert [entry.node_id for entry in entries] == ["LBNL-A", "LBNL-B", "LBNL-C"]
    for qid, (node, entry) in enumerate(zip(qpus, entries, strict=True), 1):
        assert node is net.nodes[f"QPU_{qid}"]
        assert entry.qpu_id == qid
        assert entry.positions == ROLES
        assert node.qmemory.num_positions == entry.as_qpu_spec().num_positions == 120
        assert info[entry.node_id]["qubits"] == [
            {"id": pos + 1, "local_index": pos, "type": role}
            for pos, role in enumerate(ROLES)
        ]

    # A local gap-zero corridor already contains its two operand patches.
    patch = SurfaceCodeLayout(3).total_qubits
    workspace = AncillaCorridorLayout(3, gap=0).total_qubits - 2 * patch
    assert workspace == 23
    for entry in entries:
        capacity = entry.positions.count("data")
        assert divmod(capacity, patch) == (5, 15)
        assert divmod(capacity - workspace, patch) == (4, 9)
        assert capacity - workspace - 3 * patch == 26
