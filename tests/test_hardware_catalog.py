"""V40/V46: parameter fidelity through the DQC hardware resolver."""

from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
import pickle
from textwrap import indent

import pytest
import yaml

from qnpack.common.config import Config
from qnpack.dqc.config import build_sweep
from qnpack.dqc.hardware import HardwareProfileCatalog, hardware_sweep, load_hardware, resolve_hardware
from qnpack.ft.codes.surface_code import SurfaceCodeLayout
from qnpack.ft.codes.surface_code.templates import initialize, patch_round
from qnpack.ft.execution.native import make_processor, make_program
from qnpack.ft.hardware import PhysicalProfile


TESTS = Path(__file__).resolve().parent
DQC = TESTS.parent / "qnpack" / "dqc"
NAMED = TESTS / "configs/hardware_profiles.yml"
LEGACY = DQC / "parameters.yml"
FAST_ERROR = "hardware.profiles.fast.gates.two_q_error"


@pytest.fixture
def params():
    return yaml.safe_load(NAMED.read_text())


@pytest.fixture
def topology():
    return json.loads((DQC / "topology/topology_v2.json").read_text())


def test_projection_preserves_ns_channels_and_unpadded_native_schedule():
    point = load_hardware(NAMED, base_dir=DQC)
    reference, fast, shared = point.inventory.nodes
    assert shared.profile is reference.profile
    assert reference.profile.as_ft_profile() == PhysicalProfile(
        t1_ns=600000000, t2_ns=60000000,
        p_1q=.00001, p_2q=.0001, p_reset=.0001, p_meas=.001,
    )
    assert (fast.profile.emission_fidelity, fast.profile.collection_efficiency) == (.95, .4)
    layout = SurfaceCodeLayout(3)
    for entry, init_ns, round_ns in [(reference, 1000, 85900), (fast, 500, 42950)]:
        profile = entry.profile.as_ft_profile(required_operations={"init", "measure", "h", "cnot"})
        processor = make_processor(entry.node_id, layout.total_qubits, profile)
        assert processor.get_program_duration(make_program(initialize(layout.total_qubits))) == init_ns
        assert processor.get_program_duration(make_program(patch_round(layout))) == round_ns


def test_legacy_dqc_is_a_distinct_model_even_at_equal_rates_and_durations():
    point = load_hardware(LEGACY, overrides={"two_q_depolar_prob": .0001, "one_q_depolar_prob": .00001})
    profile = point.inventory.profile(1)
    assert point.catalog.legacy and not profile.parallel
    assert (profile.t1_ns, profile.t2_ns) == (1e15, 1e15)
    assert (profile.init_ns, profile.measure_ns, profile.reset_error, profile.measurement_error) == (0,) * 4
    assert (profile.single_qubit_ns, profile.cnot_ns) == (5000, 10700)
    assert (profile.one_q_error, profile.two_q_error) == (.00001, .0001)
    assert profile.gate_noise_model == "depolarizing_mixture_weight"
    with pytest.raises(ValueError, match="pauli_nonidentity_probability"):
        replace(profile, parallel=True).as_ft_profile()


def test_legacy_sweep_matches_dqc_order_precedence_and_live_config(topology):
    cfg = Config(LEGACY)
    cfg.qpu.one_q_depolar_prob = .01
    cfg.gate_durations.two_q_gate_duration = 2200
    varying = {"photon_loss": [0, .2], "two_q_depolar_prob": [.02, 0]}
    fixed = {"two_q_depolar_prob": .3, "one_q_gate_duration": 0, "T2": 60000}
    names, combos = build_sweep(cfg, varying, fixed)
    points = hardware_sweep(cfg, topology, varying_params=varying, fixed_params=fixed)
    for point, combo in zip(points, combos, strict=True):
        expected = dict(zip(names, combo))
        profile = point.inventory.profile(1)
        assert point.parameters["channel"]["photon_loss"] == expected["photon_loss"]
        assert profile.two_q_error == expected["two_q_depolar_prob"]
        assert (profile.one_q_error, profile.single_qubit_ns, profile.cnot_ns) == (.01, 0, 2200)
        assert (profile.t1_ns, profile.t2_ns) == (1e15, 60000)
    assert cfg.gate_durations.one_q_gate_duration == 5000


def test_sweep_isolates_yaml_aliases_profiles_and_network(params, topology, tmp_path):
    hardware = params["hardware"]
    hardware["assignments"]["LBNL-C"] = "fast"
    hardware["profiles"]["fast"] = hardware["profiles"]["reference"]
    params["channel"] = {"photon_loss": 0}
    source = tmp_path / "parameters.yml"
    source.write_text(yaml.safe_dump(params))
    cfg = Config(source)
    points = list(hardware_sweep(cfg, topology, varying_params={FAST_ERROR: [0, .2], "photon_loss": [0, .3]},
                                 fixed_params={FAST_ERROR: .1}))
    assert len(points) == 4
    assert len({p.catalog.catalog_hash for p in points}) == 2
    assert {(p.inventory.profile(2).two_q_error, p.parameters["channel"]["photon_loss"])
            for p in points} == {(0, 0), (0, .3), (.2, 0), (.2, .3)}
    for point in points:
        assert point.inventory.profile(1).two_q_error == .0001
        assert point.inventory.profile(2) is point.inventory.profile(3)
    assert cfg.hardware.profiles.fast.gates.two_q_error == .0001
    assert cfg.channel.photon_loss == 0


def test_immutable_catalog_and_reproducible_worker_manifest(params, topology):
    point = resolve_hardware(params, topology)
    catalog = point.catalog
    with pytest.raises(TypeError):
        catalog.assignments["LBNL-A"] = "fast"
    with pytest.raises(TypeError):
        catalog.profiles["new"] = catalog.resolve("LBNL-B")
    fast = catalog.resolve("LBNL-B")
    with pytest.raises(FrozenInstanceError):
        fast.cnot_ns = 9
    assert replace(fast, name="copy").profile_hash == fast.profile_hash
    assert replace(fast, emission_fidelity=1).profile_hash != fast.profile_hash
    snapshot = json.loads(json.dumps(point.manifest()))
    assert pickle.loads(pickle.dumps(point)).manifest() == snapshot
    topology[0]["nodes"].reverse()
    params["hardware"]["profiles"]["fast"]["memory"]["T1"] = "2e5"
    assert resolve_hardware(params, topology).manifest() == snapshot
    params["hardware"]["assignments"]["LBNL-B"] = "reference"
    assert resolve_hardware(params, topology).catalog.catalog_hash != catalog.catalog_hash
    assert point.manifest() == snapshot


@pytest.mark.parametrize("marker", ["    fast:", "    LBNL-B:", "        two_q_error:", "hardware:"])
def test_duplicate_keys_rejected_before_construction(marker, tmp_path):
    text = NAMED.read_text().replace(marker, marker + " {}\n" + marker, 1)
    path = tmp_path / "parameters.yml"
    path.write_text(text)
    with pytest.raises(ValueError, match="Duplicate YAML key"):
        Config(path)


def test_duplicate_inside_root_merge_and_legacy_compatibility(tmp_path):
    path = tmp_path / "parameters.yml"
    path.write_text("<<:\n" + indent(NAMED.read_text() + "    LBNL-B: reference\n", "  "))
    with pytest.raises(ValueError, match="Duplicate YAML key 'LBNL-B'"):
        Config(path)
    path.write_text("memory: {T1: 1, T1: 2}\n")
    assert Config(path).memory.T1 == 2


@pytest.mark.parametrize("key,value", [
    ("schema_version", True), ("schema_version", 2), ("profiles", {}),
    ("assignments", []), ("default_profile", None), ("default_profile", "unknown"),
    ("assignments", {"LBNL-A": "unknown"}), ("assignments", {1: "fast"}),
    ("extra", 0),
])
def test_reject_bad_catalog(params, key, value):
    params["hardware"][key] = value
    with pytest.raises(ValueError, match=key):
        HardwareProfileCatalog.from_params(params)


@pytest.mark.parametrize("section,key,value", [
    ("memory", "T2", 200001), ("memory", "T1", 0), ("memory", "model", "other"),
    ("memory", "T1", float("inf")), ("memory", "T2", "150 us"),
    ("gates", "one_q_error", True), ("gates", "two_q_error", 1.01),
    ("gates", "reset_error", -1), ("gates", "measurement_error", float("nan")),
    ("gates", "parallel", "true"), ("gates", "noise_model", "depolarizing_mixture_weight"),
    ("durations_ns", "cnot", -1), ("durations_ns", "init", None),
    ("durations_ns", "measure_us", 0), ("emission", "fidelity", .2),
    ("emission", "collection_efficiency", 1.01),
])
def test_reject_invalid_physics(params, section, key, value):
    params["hardware"]["profiles"]["fast"][section][key] = value
    with pytest.raises(ValueError, match="fast"):
        HardwareProfileCatalog.from_params(params)


def test_zero_values_and_unsupported_native_combinations(params):
    fast = params["hardware"]["profiles"]["fast"]
    fast["memory"].update(T1=0, T2=0)
    fast["durations_ns"]["measure"] = 0
    fast["gates"]["measurement_error"] = 0
    profile = HardwareProfileCatalog.from_params(params).resolve("LBNL-B")
    local = profile.as_ft_profile()
    assert (local.dur_meas_ns, local.p_meas, local.t1_ns, local.t2_ns) == (0,) * 4
    with pytest.raises(ValueError, match="STAB"):
        profile.as_ft_profile(formalism="KET")
    with pytest.raises(ValueError, match="rz"):
        profile.as_ft_profile(required_operations=["rz"])
    with pytest.raises(ValueError, match="parallel"):
        replace(profile, parallel=False).as_ft_profile()
    with pytest.raises(ValueError, match="timed"):
        replace(profile, init_ns=0, single_qubit_ns=0, cnot_ns=0).as_ft_profile()


@pytest.mark.parametrize("key", ["one_q_depolar_prob", "T2", "two_q_gate_duration",
                                  "unknown", "hardware.profiles.absent.memory.T1", FAST_ERROR + "_typo"])
def test_bad_or_ambiguous_overrides(params, topology, key):
    with pytest.raises(ValueError, match=key):
        resolve_hardware(params, topology, overrides={key: 0})


@pytest.mark.parametrize("section,field", [
    ("memory", "T1"), ("gate_durations", "two_q_gate_duration"),
    ("qpu", "one_q_depolar_prob"), ("logical", "hardware_profile_file"),
])
def test_reject_competing_sources(params, section, field):
    params[section] = {field: 0}
    with pytest.raises(ValueError, match="hardware.profiles"):
        HardwareProfileCatalog.from_params(params)


@pytest.mark.parametrize("section,field", [
    ("noise", "gate_error_rate_2q"), ("gate_noise", "two_q_depolar_prob"),
    ("gate_durations", "cnot"), ("qpu", "emission_duration"),
])
def test_legacy_rejects_silently_ignored_channels(section, field):
    raw = yaml.safe_load(LEGACY.read_text())
    raw.setdefault(section, {})[field] = .1
    with pytest.raises(ValueError, match=section):
        HardwareProfileCatalog.from_params(raw)


def test_dqc_cannot_silently_run_a_catalog_as_legacy(tmp_path):
    from qnpack.dqc.simulation import DQCSimulation

    mixed = tmp_path / "parameters.yml"
    mixed.write_text(LEGACY.read_text() + "\n" + NAMED.read_text()[NAMED.read_text().index("hardware:"):])
    with pytest.raises(ValueError, match="configuration resolution only"):
        DQCSimulation(parameter_file=mixed, output_dir=tmp_path)
    with pytest.raises(ValueError, match="configuration resolution only"):
        DQCSimulation(parameter_file=LEGACY, output_dir=tmp_path, fixed_params={FAST_ERROR: .1})


@pytest.mark.parametrize("field", ["two_q_depolar_prob", FAST_ERROR])
def test_misplaced_root_field_is_not_an_override(params, field):
    params[field] = .3
    with pytest.raises(ValueError, match="Misplaced sweep field"):
        HardwareProfileCatalog.from_params(params)


def test_legacy_override_can_supply_a_missing_value_but_named_profile_must_be_complete(params, topology):
    cfg = Config(LEGACY)
    del cfg.qpu["two_q_depolar_prob"]
    point = resolve_hardware(cfg, topology, overrides={"two_q_depolar_prob": .3})
    assert point.inventory.profile(1).two_q_error == .3
    del params["hardware"]["profiles"]["fast"]["gates"]["two_q_error"]
    with pytest.raises(ValueError, match="fast.*LBNL-B.*gates.two_q_error"):
        resolve_hardware(params, topology)
    with pytest.raises(ValueError, match="Unknown sweep field"):
        resolve_hardware(params, topology, overrides={FAST_ERROR: .3})
