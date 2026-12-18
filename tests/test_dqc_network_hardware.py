"""V40, V41 and V48. Construct and replay legacy and local STAB hardware."""

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import netsquid as ns
from netsquid.components.instructions import INSTR_CNOT, INSTR_H, INSTR_INIT, INSTR_MEASURE
import pytest

from qnpack.common.config import Config
from qnpack.dqc.hardware import hardware_sweep, make_stab_processor, open_stab_service, resolve_hardware
from qnpack.dqc.network import build_network, create_qpu_nodes, load_topology
from qnpack.dqc.protocols.qpu import DQC_EMIT
from qnpack.ft.codes.surface_code import SurfaceCodeLayout, templates
from qnpack.ft.execution import PositionBinding, ProgramRequest
from qnpack.ft.execution.native import make_processor, make_program, noise_model_ids
from qnpack.ft.execution.noise_models import TwoQubitDepolarNoiseModel


TEST_DIR = Path(__file__).resolve().parent
DQC_DIR = TEST_DIR.parent / "qnpack" / "dqc"


@pytest.fixture(autouse=True)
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


def _topology(switched):
    topology = load_topology("topology/topology_v2.json", DQC_DIR)
    if not switched:
        # Project the checked-in topology onto one direct BSM and its endpoints.
        graph = topology[0]
        keep = {"LBNL-A", "LBNL-B", "BSM-AB"}
        graph["nodes"] = [n for n in graph["nodes"] if n["id"] in keep]
        for node in graph["nodes"]:
            node["channels"] = [
                ch for ch in node["channels"] if ch["neighbor"]["systemRef"] in keep
            ]
        graph.update(num_nodes=3, num_qubits=80, num_channels=16)
    return topology


def _config(*, catalog=False, heterogeneous=True):
    if catalog:
        cfg = Config(TEST_DIR / "configs/hardware_profiles.yml")
        if not heterogeneous:
            del cfg.hardware["assignments"]
    else:
        cfg = Config(DQC_DIR / "parameters.yml")
        cfg.sim.formalism = "STAB"
    return cfg


def _wiring(network, switched):
    net, qpus, bsms, controller, qpu_info, bsm_info = network
    assert (net.q_switch is not None) == (net.c_switch is not None) == switched
    assert len(bsms) == (3 if switched else 1)
    assert net.nodes[controller.name] is controller
    source = "switch" if switched else "BSM-AB"
    for node in qpus:
        assert net.nodes[node.name] is node
        for port in ("ctrl_port", "clk_port", "comm_port"):
            assert node.ports[port].is_connected
        for prefix in ("clk_from", "bsm_res_from"):
            circuit = node.ports[f"{prefix}_{source}"]
            factory = node.ports[f"factory_{prefix}_{source}"]
            assert circuit.is_connected and factory.is_connected
            assert circuit.connected_port.component is not factory.connected_port.component
    # Compare both endpoint connections and unused ports, ignoring NetSquid object IDs.
    endpoints = {
        (node.name, key): port.connected_port.component.name if port.is_connected else None
        for node in net.nodes.values() for key, port in node.ports.items()
    }
    return qpu_info, bsm_info, endpoints


@pytest.mark.parametrize("switched", [False, True], ids=["direct", "switched"])
@pytest.mark.parametrize("heterogeneous", [False, True], ids=["homogeneous", "heterogeneous"])
def test_factory_preserves_network_and_binds_each_profile_once(switched, heterogeneous):
    topology = _topology(switched)
    legacy = build_network(_config(), topology)
    expected_wiring = _wiring(legacy, switched)
    for node in legacy[1]:
        cnot, = node.qmemory.get_physical_instructions(instruction=INSTR_CNOT)
        assert cnot.duration == 10700 and not cnot.parallel

    calls = []

    def factory(name, entry):
        processor = make_stab_processor(name, entry)
        calls.append((name, entry, processor))
        return processor

    topology[0]["nodes"].reverse()
    cfg = _config(catalog=True, heterogeneous=heterogeneous)
    actual = build_network(cfg, topology, processor_factory=factory)
    assert _wiring(actual, switched) == expected_wiring
    labels = ["LBNL-A", "LBNL-B", "LBNL-C"] if switched else ["LBNL-A", "LBNL-B"]
    assert [entry.node_id for _, entry, _ in calls] == labels
    net, qpus, *_ = actual
    assert len({id(node.qmemory) for node in qpus}) == len(labels)
    for qid, (node, (name, entry, processor)) in enumerate(zip(qpus, calls, strict=True), 1):
        assert node.qmemory is processor is node.subcomponents["QPU"]
        assert name == processor.name == f"QPU_{qid}_proc"
        assert entry.qpu_id == qid
        assert net.hardware_inventory.nodes[qid - 1] is entry
        assert entry.positions == ("communication",) * 20 + ("data",) * 20
        assert processor.num_positions == len(entry.positions)
        spec = entry.as_qpu_spec()
        assert (spec.qpu_id, spec.num_positions) == (qid, processor.num_positions)
        assert spec.profile == entry.profile.as_ft_profile()
        fast = heterogeneous and entry.node_id == "LBNL-B"
        assert entry.profile_name == ("fast" if fast else "reference")
        table = {p.instruction: p for p in processor.get_physical_instructions()}
        assert [table[g].duration for g in (INSTR_INIT, INSTR_H, INSTR_CNOT, INSTR_MEASURE)] == (
            [500, 2500, 5350, 2500] if fast else [1000, 5000, 10700, 5000]
        )
        assert table[INSTR_CNOT].parallel
        noise = table[INSTR_CNOT].quantum_noise_model
        assert isinstance(noise, TwoQubitDepolarNoiseModel)
        assert noise.properties["depolar_prob"] == (.001 if fast else .0001)
        for position in processor.mem_positions:
            props = position.models["noise_model"].properties
            assert (props["T1"], props["T2"]) == ((200000, 150000) if fast else (6e8, 6e7))


def test_node_factory_receives_exact_positions_and_individual_capacity():
    topology = _topology(False)
    graph = topology[0]
    node_b = next(node for node in graph["nodes"] if node["id"] == "LBNL-B")
    node_b["qubitSettings"]["qubits"] = [
        {"ID": "3", "type": "communication"},
        {"ID": "1", "type": "communication"},
        {"ID": "2", "type": "data"},
    ]
    graph["num_qubits"] = 43
    cfg = _config(catalog=True)
    entries = []

    def factory(name, entry):
        entries.append(entry)
        return make_stab_processor(name, entry)

    nodes, info = create_qpu_nodes(
        cfg, topology, cfg.channel.fiber_depolar_rate, processor_factory=factory,
    )
    assert [node.qmemory.num_positions for node in nodes] == [40, 3]
    assert entries[1].positions == ("communication", "data", "communication")
    assert {q["local_index"]: q["type"] for q in info["LBNL-B"]["qubits"]} == (
        dict(enumerate(entries[1].positions))
    )


def test_network_processors_own_independent_state_and_run_native_patch():
    cfg = _config(catalog=True)
    _, nodes, *_ = build_network(cfg, _topology(True), processor_factory=make_stab_processor)
    reference, fast, idle = (node.qmemory for node in nodes)
    # A and C share a profile, but mutable noise models belong to the processor.
    a_memory = reference.mem_positions[20].models["noise_model"]
    assert a_memory is not idle.mem_positions[20].models["noise_model"]
    for gate in (INSTR_INIT, INSTR_H, INSTR_CNOT, INSTR_MEASURE):
        a, = reference.get_physical_instructions(instruction=gate)
        c, = idle.get_physical_instructions(instruction=gate)
        assert a.quantum_noise_model is not c.quantum_noise_model

    # Execute serially on the attached processors, without a session or network workers.
    layout = SurfaceCodeLayout(3)
    mapping = list(range(20, 20 + layout.total_qubits))
    for processor, duration in ((reference, 86_900), (fast, 43_450)):
        start = ns.sim_time()
        for template in (templates.initialize(layout.total_qubits), templates.patch_round(layout)):
            program = make_program(template)
            processor.execute_program(program, qubit_mapping=mapping)
            ns.sim_run()
        assert ns.sim_time() - start == duration
        assert set(program.output) - {"last"} == {s.name for s in layout.all_stabilizers}
        assert all(processor.mem_positions[i].is_empty for i in range(20))
        assert all(position.is_empty for position in idle.mem_positions)


def test_resolved_sweep_point_builds_with_exact_overrides():
    topology = _topology(True)
    cfg = _config(catalog=True)
    point = resolve_hardware(cfg, topology, overrides={
        "hardware.profiles.fast.gates.two_q_error": .02,
        "hardware.profiles.fast.durations_ns.cnot": 2200,
    })
    net, nodes, *_ = build_network(point, topology, processor_factory=make_stab_processor)
    assert net.hardware_inventory is point.inventory
    assert cfg.hardware.profiles.fast.durations_ns.cnot == 5350
    for node, duration, rate in zip(nodes, (10700, 2200, 10700), (.0001, .02, .0001), strict=True):
        cnot, = node.qmemory.get_physical_instructions(instruction=INSTR_CNOT)
        assert cnot.duration == duration
        assert cnot.quantum_noise_model.properties["depolar_prob"] == rate


def _run_sweep_point(net, epoch, expected_ns):
    """Reuse local positions and program names across independent sessions."""
    layout = SurfaceCodeLayout(3)
    init = templates.initialize(layout.total_qubits)
    cycle = templates.patch_round(layout)
    patches = {
        entry.qpu_id: tuple(PositionBinding(entry.qpu_id, i, "patch", epoch)
                            for i in range(20, 20 + layout.total_qubits))
        for entry in net.hardware_inventory.nodes
    }
    live = {b for patch in patches.values() for b in patch}
    service = open_stab_service(net, run_id="sweep", session_id=f"point-{epoch}",
                                is_live=live.__contains__)
    start = ns.sim_time()
    try:
        if epoch > 1:
            old = tuple(PositionBinding(1, b.position, "patch", epoch - 1) for b in patches[1])
            with pytest.raises(ValueError, match="stale"):
                service.submit(ProgramRequest("sweep", "prep", "old", 1, init, old))
        # A previous run's initialization cannot qualify these positions.
        with pytest.raises(ValueError, match="Initialize"):
            service.submit(ProgramRequest("sweep", "check", "early", 1, cycle, patches[1])).result(0)
        rounds = []
        for qid, patch in patches.items():
            service.submit(ProgramRequest("sweep", "prep", f"init-{qid}", qid, init, patch))
            rounds.append(service.submit(ProgramRequest("sweep", "check", f"round-{qid}", qid,
                                                        cycle, patch)))
        ns.sim_run()
        results = [job.result(0) for job in rounds]
        assert [r.finished_ns - start for r in results] == expected_ns
        assert ns.sim_time() - start == max(expected_ns)
        for qid, result in enumerate(results, 1):
            assert len(result.records) == 8 and set(result.touched) == set(patches[qid])
            processor = net.nodes[f"QPU_{qid}"].qmemory
            # The last data CNOT on this qubit ends one readout before local completion.
            local_tail = 2_500 if qid == 2 else 5_000
            assert processor.delta_time([25]) == [local_tail + ns.sim_time() - result.finished_ns]
    finally:
        service.close().result(timeout=0)


@pytest.mark.parametrize("field,original,changed", [
    ("gates.two_q_error", .0001, .02),
    ("durations_ns.cnot", 10_700, 11_700),
])
def test_shared_profile_sweep_replays_original_hardware_and_timing(field, original, changed):
    cfg = _config(catalog=True)
    cfg.hardware.assignments["LBNL-C"] = "reference"  # A inherits the same profile.
    topology = _topology(True)
    baseline = resolve_hardware(cfg, topology).manifest()
    axis = {f"hardware.profiles.reference.{field}": [original, changed, original]}
    points = hardware_sweep(cfg, topology, varying_params=axis)
    processors = []  # Keep prior models alive so their identities cannot be recycled.
    seen = set()
    for epoch, point in zip((1, 2, 3), points, strict=True):
        modified = epoch == 2
        manifest = json.loads(json.dumps(point.manifest()))
        assert (manifest["catalog_hash"] != baseline["catalog_hash"]) == modified
        if not modified:
            assert manifest == baseline
        mapping = [(n["node_id"], n["qpu_id"], n["profile"], n["assignment_source"])
                   for n in manifest["nodes"]]
        assert mapping == [("LBNL-A", 1, "reference", "default"), ("LBNL-B", 2, "fast", "explicit"),
                           ("LBNL-C", 3, "reference", "explicit")]
        net, nodes, *_ = build_network(point, topology, processor_factory=make_stab_processor)
        assert net.hardware_inventory is point.inventory
        assert ns.get_qstate_formalism() == ns.QFormalism.STAB
        for node, row, prior in zip(nodes, manifest["nodes"], baseline["nodes"], strict=True):
            affected = modified and row["profile"] == "reference"
            assert (row["profile_hash"] != prior["profile_hash"]) == affected
            assert row["positions"] == ["communication"] * 20 + ["data"] * 20
            model = manifest["profiles"][row["profile"]]
            expected = baseline["profiles"][row["profile"]].copy()
            if affected:
                expected["cnot_ns" if field == "durations_ns.cnot" else "two_q_error"] = changed
            assert model == expected
            processor = node.qmemory
            assert all(pos.is_empty for pos in processor.mem_positions)
            ids = noise_model_ids(processor)
            assert ids and seen.isdisjoint(ids)
            seen.update(ids)
            processors.append(processor)
            cnot, = processor.get_physical_instructions(instruction=INSTR_CNOT)
            assert cnot.duration == model["cnot_ns"]
            assert cnot.quantum_noise_model.properties["depolar_prob"] == model["two_q_error"]
        # Seven CNOTs on the critical path. Changing only error probability costs no time.
        ref = 93_900 if modified and field == "durations_ns.cnot" else 86_900
        _run_sweep_point(net, epoch, [ref, 43_450, ref])
        assert point.manifest() == manifest
    assert resolve_hardware(cfg, topology).manifest() == baseline


@pytest.mark.parametrize("case,reason", [
    ("stale_roles", "roles"), ("stale_capacity", "positions"),
    ("configured_ket", "STAB"), ("active_ket", "STAB"),
    ("serial_b", "parallel"), ("legacy", "Legacy"),
])
def test_preflight_rejects_incompatible_inputs_before_first_constructor(case, reason):
    topology = _topology(True)
    cfg = _config(catalog=case != "legacy")
    if case.startswith("stale"):
        cfg = resolve_hardware(cfg, topology)
        c = next(node for node in topology[0]["nodes"] if node["id"] == "LBNL-C")
        qubits = c["qubitSettings"]["qubits"]
        if case == "stale_roles":
            qubits[0]["type"] = "data"
        else:
            qubits.pop()
    elif case == "configured_ket":
        cfg.sim.formalism = "KET"
    elif case == "active_ket":
        ns.set_qstate_formalism(ns.QFormalism.KET)
    elif case == "serial_b":
        cfg.hardware.profiles.fast.gates.parallel = False

    with pytest.raises(ValueError, match=reason):
        build_network(cfg, topology, processor_factory=lambda *_: pytest.fail("constructed too early"))


def test_named_profiles_never_fall_back_to_legacy_construction():
    with pytest.raises(ValueError, match="processor_factory"):
        build_network(_config(catalog=True), _topology(False))


@pytest.mark.parametrize("defect,reason", [
    ("capacity", "capacity"), ("wrong_profile", "duration"), ("name", "name"),
    ("reused", "attached"), ("shared_gate", "shared"), ("shared_memory", "shared"),
])
def test_reject_faulty_constructor(defect, reason):
    cfg = _config(catalog=True, heterogeneous=defect == "wrong_profile")
    first = None
    first_entry = None

    def factory(name, entry):
        nonlocal first, first_entry
        if first is not None and defect == "reused":
            return first
        if defect == "capacity":
            return make_processor(name, 39, entry.profile.as_ft_profile())
        if defect == "name":
            name = "unrelated"
        if first is not None and defect == "wrong_profile":
            entry = first_entry
        processor = make_stab_processor(name, entry)
        if first is None:
            first, first_entry = processor, entry
        elif defect == "shared_gate":
            a, = first.get_physical_instructions(instruction=INSTR_CNOT)
            b, = processor.get_physical_instructions(instruction=INSTR_CNOT)
            b.quantum_noise_model = a.quantum_noise_model
        elif defect == "shared_memory":
            processor.mem_positions[0].models["noise_model"] = first.mem_positions[0].models["noise_model"]
        return processor

    with pytest.raises(ValueError, match=reason):
        build_network(cfg, _topology(True), processor_factory=factory)


def test_mutated_hardware_snapshot_cannot_mask_a_different_configuration():
    topology = _topology(False)
    point = resolve_hardware(_config(catalog=True), topology)
    point.parameters["hardware"]["assignments"]["LBNL-A"] = "fast"
    with pytest.raises(ValueError, match="changed after resolution"):
        build_network(point, topology, processor_factory=lambda *_: pytest.fail("constructed too early"))


def test_legacy_point_keeps_live_calibration_overrides():
    topology = _topology(False)
    point = resolve_hardware(_config(), topology, overrides={
        "emission_fidelity": .9, "collection_efficiency": .5, "two_q_gate_duration": 0,
    })
    _, nodes, *_ = build_network(point, topology)
    for node in nodes:
        emit, = node.qmemory.get_physical_instructions(instruction=DQC_EMIT)
        assert (emit.quantum_noise_model.fidelity, emit.quantum_noise_model.collection_efficiency) == (.9, .5)
        cnot, = node.qmemory.get_physical_instructions(instruction=INSTR_CNOT)
        assert cnot.duration == 0 and not cnot.parallel


@pytest.mark.parametrize("overrides", [
    {"one_q_depolar_prob": "1e-5", "two_q_depolar_prob": "2e-4",
     "one_q_gate_duration": "1.1e3", "two_q_gate_duration": "2.2e3",
     "T1": "7.2e4", "T2": "4.8e4"},
    {"emission_fidelity": "0.93", "collection_efficiency": "0.82"},
    {"one_q_depolar_prob": "0", "two_q_depolar_prob": "0", "collection_efficiency": "0",
     "one_q_gate_duration": "0", "two_q_gate_duration": "0", "T1": "0", "T2": "0"},
], ids=["gates-memory", "emission", "zeros"])
def test_legacy_point_builds_from_normalized_physics_without_mutation(overrides):
    topology = _topology(False)
    cfg = _config()
    source = deepcopy(cfg._munch)
    point = resolve_hardware(cfg, topology, overrides=overrides)
    numeric = resolve_hardware(cfg, topology, overrides={k: float(v) for k, v in overrides.items()})
    assert point.manifest() == numeric.manifest()
    snapshot = deepcopy(point.parameters)
    _, nodes, *_ = build_network(point, topology)
    for qid, node in enumerate(nodes, 1):
        profile = point.inventory.profile(qid)
        memory = node.qmemory.mem_positions[0].models["noise_model"]
        assert (memory.properties["T1"], memory.properties["T2"]) == (profile.t1_ns, profile.t2_ns)
        for gate, duration, rate in (
            (INSTR_H, profile.single_qubit_ns, profile.one_q_error),
            (INSTR_CNOT, profile.cnot_ns, profile.two_q_error),
        ):
            instruction, = node.qmemory.get_physical_instructions(instruction=gate)
            assert instruction.duration == duration
            if rate:
                assert instruction.quantum_noise_model.properties["depolar_rate"] == rate
            else:
                assert instruction.quantum_noise_model is None
        emit, = node.qmemory.get_physical_instructions(instruction=DQC_EMIT)
        model = emit.quantum_noise_model
        assert (model.fidelity, model.collection_efficiency) == (
            profile.emission_fidelity, profile.collection_efficiency)
        # Exercise both arithmetic operations that used to fail on raw strings.
        with patch("qnpack.dqc.models.node_builder.random") as rng:
            rng.random.return_value = 0.5
            model.error_operation(ns.qubits.create_qubits(1))
    assert cfg._munch == source
    assert point.parameters == snapshot


@pytest.mark.parametrize("builder,extra", [(build_network, ()), (create_qpu_nodes, (0,))])
def test_direct_legacy_builders_reject_obsolete_profile_file(builder, extra):
    cfg = _config()
    cfg._munch.logical = {"hardware_profile_file": "obsolete.yml"}
    with pytest.raises(ValueError, match=r"logical\.hardware_profile_file.*hardware\.profiles"):
        builder(cfg, _topology(False), *extra)
