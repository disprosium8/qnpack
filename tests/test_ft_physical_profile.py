"""The distributed physical profile is usable without experiment or simulator imports."""

from dataclasses import FrozenInstanceError, replace
import math

import pytest

from qnpack.ft.hardware import PhysicalProfile, resolve_profile


def test_profile_is_a_snapshot_and_a_stable_cache_key():
    params = {
        "noise": {"gate_error_rate": "1e-4", "gate_error_rate_1q": 0},
        "gate_durations": {"hadamard": "12.5", "single_qubit": 0},
    }
    profile = resolve_profile(params)
    lookup = {profile: "original"}
    params["noise"]["gate_error_rate"] = 0.25
    params["gate_durations"]["hadamard"] = 10
    assert resolve_profile(params) not in lookup
    assert lookup[PhysicalProfile(p_2q=1e-4, dur_h_ns=12.5, dur_1q_ns=0)] == "original"
    with pytest.raises(FrozenInstanceError):
        profile.p_idle = 0.5


def test_mask_preserves_every_duration_and_padding():
    params = {
        "gate_noise": {"one_q_depolar_prob": 0.1, "two_q_depolar_prob": 0.2,
                       "measurement_flip_prob": 0.3, "reset_flip_prob": 0.4,
                       "idle_depolar_prob": 0.5},
        "memory": {"T1": 10, "T2": 5},
        "gate_durations": {"init": 1, "hadamard": 2, "single_qubit": 3,
                           "cnot": 4, "measure": 5},
    }
    noisy = resolve_profile(params)
    quiet = resolve_profile(params, no_noise=True)
    assert quiet == noisy.without_noise() == PhysicalProfile(
        idle_padding=True, dur_init_ns=1, dur_h_ns=2, dur_1q_ns=3,
        dur_cnot_ns=4, dur_meas_ns=5,
    )
    assert noisy.gate_probability_convention == "pauli_nonidentity_probability"
    assert noisy.idle_basis == "per_padded_cnot_layer"
    assert noisy.memory_model == "netsquid_stab_t1t2_pauli"
    assert noisy.memory_pauli_probs(10 * math.log(2)) == pytest.approx((.125, .125, .25))
    assert quiet.memory_pauli_probs(100) == (0, 0, 0)


def test_local_settings_are_independent_of_epr_and_decoder_priors():
    profile = resolve_profile({"epr": {"fidelity": 0.88, "latency_ns": 9000},
                               "decoder": {"p_data": 0.02}})
    assert profile == PhysicalProfile()


@pytest.mark.parametrize("kwargs", [
    {"p_1q": math.nan}, {"p_2q": 1.1}, {"p_meas": -0.01}, {"p_reset": math.inf},
    {"p_idle": .01}, {"idle_padding": 1}, {"t1_ns": 100}, {"t2_ns": 100},
    {"t1_ns": 100, "t2_ns": 101}, {"dur_h_ns": -1}, {"dur_cnot_ns": math.nan},
    {"dur_init_ns": math.inf}, {"dur_1q_ns": -1}, {"dur_meas_ns": -1},
    {"p_idle": True, "idle_padding": True}, {"dur_init_ns": "2"},
])
def test_invalid_direct_profile_rejected(kwargs):
    with pytest.raises(ValueError):
        replace(PhysicalProfile(), **kwargs)


@pytest.mark.parametrize("dt_ns", [-1, math.inf, math.nan])
def test_invalid_elapsed_time_rejected(dt_ns):
    with pytest.raises(ValueError, match="dt_ns"):
        PhysicalProfile().memory_pauli_probs(dt_ns)


@pytest.mark.parametrize("params,field", [
    ({"noise": {"gate_error_rate": 0.1}, "gate_noise": {"one_q_depolar_prob": 0.2}},
     "one_q_depolar_prob"),
    ({"noise": {"t1_ns": -100}}, "t1_ns"),
    ({"gate_durations": {"cnot": "unknown"}}, "cnot"),
    ({"noise": []}, "noise"),
    ({"memory": {"T2": "nan"}}, "T2"),
    (None, "mapping"),
])
def test_configuration_error_names_field_even_with_mask(params, field):
    with pytest.raises(ValueError, match=field):
        resolve_profile(params, no_noise=True)
