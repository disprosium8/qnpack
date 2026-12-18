"""Analytic limits of the stabilizer memory channel, independent of simulators."""

import math

import pytest

from qnpack.ft.hardware import t1t2_pauli_probs


@pytest.mark.parametrize("dt_ns", [0, -1])
def test_nonpositive_wait_is_identity(dt_ns):
    assert t1t2_pauli_probs(dt_ns, 1000, 500) == (0, 0, 0)


@pytest.mark.parametrize("t1_ns,t2_ns,expected", [
    (1000, 1000, (1 / 8, 1 / 8, 1 / 8)),
    (1000, 500, (1 / 8, 1 / 8, 1 / 4)),
    # Preserve the helper's lower bound on Z for an overlong T2.
    (1000, 4000, (1 / 8, 1 / 8, 0)),
])
def test_pauli_weights_at_one_t1_half_life(t1_ns, t2_ns, expected):
    # The longitudinal decay factor is 1/2. Halving T2 squares that factor.
    dt_ns = t1_ns * math.log(2)
    assert t1t2_pauli_probs(dt_ns, t1_ns, t2_ns) == pytest.approx(expected)


@pytest.mark.parametrize("off", [0, math.inf])
def test_disabled_relaxation_or_dephasing(off):
    dt_ns = 1000 * math.log(2)
    assert t1t2_pauli_probs(dt_ns, off, off) == (0, 0, 0)
    assert t1t2_pauli_probs(dt_ns, off, 1000) == pytest.approx((0, 0, 1 / 4))
    assert t1t2_pauli_probs(dt_ns, 1000, off) == pytest.approx((1 / 8, 1 / 8, 0))
