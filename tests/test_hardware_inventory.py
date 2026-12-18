"""Join the §17.2 profile catalog to physical topology positions (V46)."""

from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path

import pytest
import yaml

from qnpack.dqc.hardware.catalog import HardwareProfileCatalog
from qnpack.dqc.hardware.inventory import HardwareInventory


TEST_DIR = Path(__file__).resolve().parent
DQC_DIR = TEST_DIR.parent / "qnpack" / "dqc"


@pytest.fixture
def params():
    return yaml.safe_load((TEST_DIR / "configs/hardware_profiles.yml").read_text())


@pytest.fixture
def topology():
    return json.loads((DQC_DIR / "topology/topology_v2.json").read_text())


def test_catalog_join_by_node_id(params, topology):
    catalog = HardwareProfileCatalog.from_params(params)
    inventory = HardwareInventory.from_topology(catalog, topology)
    assert [(n.node_id, n.qpu_id, n.profile_name, n.assignment_source) for n in inventory.nodes] == [
        ("LBNL-A", 1, "reference", "default"),
        ("LBNL-B", 2, "fast", "explicit"),
        ("LBNL-C", 3, "reference", "default"),
    ]
    for entry in inventory.nodes:
        assert entry.positions == ("communication",) * 20 + ("data",) * 20
        assert inventory.profile(entry.qpu_id) is entry.profile
        assert entry.profile_hash == catalog.resolve(entry.node_id).profile_hash

    nodes = topology[0]["nodes"]
    nodes.reverse()
    for node in nodes:
        node["label"] = node["systemSettings"]["name"] = "QPU_1"
    assert HardwareInventory.from_topology(catalog, topology) == inventory


def test_all_default_and_exhaustive_assignments(params, topology):
    hardware = params["hardware"]
    del hardware["assignments"]
    inventory = HardwareInventory.from_topology(HardwareProfileCatalog.from_params(params), topology)
    assert all((n.profile_name, n.assignment_source) == ("reference", "default")
               for n in inventory.nodes)

    del hardware["default_profile"]
    hardware["assignments"] = {"LBNL-C": "fast", "LBNL-A": "fast", "LBNL-B": "reference"}
    inventory = HardwareInventory.from_topology(HardwareProfileCatalog.from_params(params), topology)
    assert [n.profile_name for n in inventory.nodes] == ["fast", "reference", "fast"]
    assert all(n.assignment_source == "explicit" for n in inventory.nodes)

    del hardware["assignments"]["LBNL-C"]
    with pytest.raises(ValueError, match="LBNL-C"):
        HardwareInventory.from_topology(HardwareProfileCatalog.from_params(params), topology)


def test_legacy_uses_actual_topology_capacity(topology):
    legacy = yaml.safe_load((DQC_DIR / "parameters.yml").read_text())
    assert legacy["qpu"]["qubits"] == 22
    inventory = HardwareInventory.from_topology(HardwareProfileCatalog.from_params(legacy), topology)
    assert [(n.profile_name, n.assignment_source, len(n.positions)) for n in inventory.nodes] == [
        ("legacy_dqc", "legacy", 40),
    ] * 3


def test_positions_follow_qubit_ids_and_remain_immutable(params):
    qubits = [
        {"ID": "3", "type": "communication"},
        {"ID": 1, "type": "communication"},
        {"ID": "2", "type": "data"},
    ]
    topology = [{"nodes": [{"id": "LBNL-B", "systemSettings": {"type": "QNode"},
                            "qubitSettings": {"qubits": qubits}}]}]
    inventory = HardwareInventory.from_topology(HardwareProfileCatalog.from_params(params), topology)
    qubits[0]["type"] = "data"
    entry, = inventory.nodes
    assert entry.positions == ("communication", "data", "communication")
    with pytest.raises(FrozenInstanceError):
        entry.qpu_id = 2
    with pytest.raises(FrozenInstanceError):
        inventory.nodes = ()
    with pytest.raises(TypeError):
        entry.positions[0] = "data"
    with pytest.raises(ValueError, match="tuple"):
        replace(entry, positions=["data"])
    for bad_id in (0, -1, 2, True, 1.0, "1"):
        with pytest.raises(ValueError, match="QPU ID"):
            inventory.profile(bad_id)


def test_direct_inventory_construction_preserves_lookup_order(params, topology):
    a, b, c = HardwareInventory.from_topology(
        HardwareProfileCatalog.from_params(params), topology,
    ).nodes
    for nodes in ([a, b, c], (c, b, a), (a, c), (a, replace(b, node_id=a.node_id))):
        with pytest.raises(ValueError):
            HardwareInventory(nodes)


@pytest.mark.parametrize("target", ["QPU_1", "lbnl-b", "BSM-AB"])
def test_invalid_target_fails_even_with_default(params, topology, target):
    params["hardware"]["assignments"] = {target: "fast"}
    catalog = HardwareProfileCatalog.from_params(params)
    with pytest.raises(ValueError, match=rf"hardware\.assignments\.{target}.*fast"):
        HardwareInventory.from_topology(catalog, topology)


@pytest.mark.parametrize("target", ["LBNL-A", "BSM-AB"])
def test_duplicate_ids_include_non_qnodes(params, topology, target):
    nodes = topology[0]["nodes"]
    nodes.append({"id": target, "systemSettings": {"type": "BSMNode"}})
    with pytest.raises(ValueError, match=f"duplicates.*{target}"):
        HardwareInventory.from_topology(HardwareProfileCatalog.from_params(params), topology)


@pytest.mark.parametrize("topology", [
    {}, [], [{}, {}], [None], [{}], [{"nodes": []}], [{"nodes": [None]}],
    [{"nodes": [{"id": " ", "systemSettings": {"type": "QNode"}}]}],
    [{"nodes": [{"id": "A"}]}],
    [{"nodes": [{"id": "A", "systemSettings": {"type": "BSMNode"}}]}],
    [{"nodes": [{"id": "A", "systemSettings": {"type": "QNode"}}]}],
])
def test_invalid_topology(params, topology):
    del params["hardware"]["assignments"]
    with pytest.raises(ValueError, match="topology|QNode"):
        HardwareInventory.from_topology(HardwareProfileCatalog.from_params(params), topology)


@pytest.mark.parametrize("field,value", [
    ("ID", 0), ("ID", 41), ("ID", 2), ("ID", 1.5), ("ID", True), ("ID", None),
    ("ID", "-1"), ("ID", "bad"), ("type", None), ("type", "unknown"),
])
def test_invalid_qubit_settings(params, topology, field, value):
    node = next(n for n in topology[0]["nodes"] if n["id"] == "LBNL-B")
    node["qubitSettings"]["qubits"][0][field] = value
    with pytest.raises(ValueError, match=rf"LBNL-B.*qubits\[\d+\]\.{field}"):
        HardwareInventory.from_topology(HardwareProfileCatalog.from_params(params), topology)
