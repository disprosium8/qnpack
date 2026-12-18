"""Local physical channels and instruction durations for the distributed FT trials."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
import math
from numbers import Real
from typing import ClassVar


@dataclass(frozen=True, slots=True, kw_only=True)
class PhysicalProfile:
    """Resolved local settings, independent of EPR delivery and decoder priors.

    H/X/Z and padded idles use uniform nonidentity Pauli draws (p/3 each).
    A CNOT uses one joint draw (p/15 each). Reset flips happen after init,
    measurement flips before readout. Each padded spectator idle takes one
    CNOT duration. Elapsed-time memory noise is a separate mechanism.
    """

    p_1q: float = 0.0
    p_2q: float = 0.0
    p_meas: float = 0.0
    p_reset: float = 0.0
    p_idle: float = 0.0
    t1_ns: float = 0.0
    t2_ns: float = 0.0
    idle_padding: bool = False
    dur_init_ns: float = 1000.0
    dur_h_ns: float = 5000.0
    dur_1q_ns: float = 5000.0
    dur_cnot_ns: float = 10700.0
    dur_meas_ns: float = 5000.0

    gate_probability_convention: ClassVar[str] = "pauli_nonidentity_probability"
    idle_basis: ClassVar[str] = "per_padded_cnot_layer"
    memory_model: ClassVar[str] = "netsquid_stab_t1t2_pauli"

    def __post_init__(self) -> None:
        for name in ("p_1q", "p_2q", "p_meas", "p_reset", "p_idle"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Real) or not 0 <= value <= 1:
                raise ValueError(f"{name} must be a probability in [0, 1]")
        for name in ("t1_ns", "t2_ns", "dur_init_ns", "dur_h_ns", "dur_1q_ns",
                     "dur_cnot_ns", "dur_meas_ns"):
            value = getattr(self, name)
            if (isinstance(value, bool) or not isinstance(value, Real)
                    or not math.isfinite(value) or value < 0):
                raise ValueError(f"{name} must be finite and nonnegative")
        if bool(self.t1_ns) != bool(self.t2_ns):
            raise ValueError("Set both t1_ns and t2_ns or disable both")
        if self.t2_ns > self.t1_ns:
            raise ValueError("NetSquid requires t2_ns <= t1_ns")
        if not isinstance(self.idle_padding, bool) or (not self.idle_padding and self.p_idle):
            raise ValueError("idle_padding must be boolean and enabled for nonzero idle noise")

    def without_noise(self) -> "PhysicalProfile":
        """Mask local channels while retaining durations and scheduled idle gates."""
        return replace(self, p_1q=0.0, p_2q=0.0, p_meas=0.0, p_reset=0.0,
                       p_idle=0.0, t1_ns=0.0, t2_ns=0.0)

    def memory_pauli_probs(self, dt_ns: float) -> tuple[float, float, float]:
        """Return the stabilizer approximation for one elapsed interval."""
        if not math.isfinite(dt_ns) or dt_ns < 0:
            raise ValueError("dt_ns must be finite and nonnegative")
        return t1t2_pauli_probs(dt_ns, self.t1_ns, self.t2_ns)


_DEFAULT = PhysicalProfile()


def _number(name, value, *, probability=False):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid {name}: {value!r}") from exc
    if not math.isfinite(value) or value < 0 or (probability and value > 1):
        raise ValueError(f"Invalid {name}: {value}")
    return value


def resolve_profile(params: Mapping, no_noise: bool = False) -> PhysicalProfile:
    """Resolve distributed YAML or legacy adapter fields into an immutable snapshot.

    Ignore unrelated experiment sections. Resolve padding and validate supplied
    rates before masking. The legacy coherence sentinel applies only on input.
    """
    if not isinstance(params, Mapping):
        raise ValueError("Profile parameters must be a mapping")

    def section(name):
        values = params.get(name, {})
        if not isinstance(values, Mapping):
            raise ValueError(f"{name} must be a mapping")
        return values

    noise = section("noise")
    gates = section("gate_noise")
    memory = section("memory")
    durations = section("gate_durations")

    def rate(key, old_key, *, gate=False, coherence=False):
        legacy = memory if coherence else gates
        source = "gate_error_rate" if gate and key not in noise else key
        value = _number(source, noise.get(source, 0) or 0, probability=not coherence)
        if old_key in legacy:
            old = _number(old_key, legacy[old_key] or 0, probability=not coherence)
            if source in noise and value != old:
                raise ValueError(f"Conflicting {source} and {old_key}")
            return old
        return value

    t1 = rate("t1_ns", "T1", coherence=True)
    t2 = rate("t2_ns", "T2", coherence=True)
    if not (t1 and t2) or min(t1, t2) >= 1e15:
        t1 = t2 = 0.0

    idle = rate("idle_error_rate", "idle_depolar_prob")
    h = durations.get("hadamard", durations.get("single_qubit", _DEFAULT.dur_h_ns))
    profile = PhysicalProfile(
        p_1q=rate("gate_error_rate_1q", "one_q_depolar_prob", gate=True),
        p_2q=rate("gate_error_rate_2q", "two_q_depolar_prob", gate=True),
        p_meas=rate("measurement_error_rate", "measurement_flip_prob"),
        p_reset=rate("reset_error_rate", "reset_flip_prob"),
        p_idle=idle, t1_ns=t1, t2_ns=t2,
        idle_padding=params.get("idle_padding", idle > 0),
        dur_init_ns=_number("init", durations.get("init", _DEFAULT.dur_init_ns)),
        dur_h_ns=_number("hadamard", h),
        dur_1q_ns=_number("single_qubit", durations.get("single_qubit", h)),
        dur_cnot_ns=_number("cnot", durations.get("cnot", _DEFAULT.dur_cnot_ns)),
        dur_meas_ns=_number("measure", durations.get("measure", _DEFAULT.dur_meas_ns)),
    )
    return profile.without_noise() if no_noise else profile


def t1t2_pauli_probs(
    dt_ns: float,
    t1_ns: float,
    t2_ns: float,
) -> tuple[float, float, float]:
    """Compute Pauli-twirled (p_x, p_y, p_z) for NetSquid's ``T1T2NoiseModel``.

    In stabilizer formalisms (``STAB`` and ``TableauSimulatorRepr``),
    NetSquid's ``T1T2NoiseModel._random_pauli_noise`` applies a Pauli channel
    over elapsed time ``dt_ns`` with probabilities:

    - If ``T1 > 0``: ``p_x = p_y = (1 - exp(-dt / T1)) / 4``
    - If ``T2 > 0``: ``p_z = max(0, (1 - exp(-dt / T2)) / 2 - p_x)``

    Parameters
    ----------
    dt_ns : float
        Elapsed memory storage time in nanoseconds.
    t1_ns : float
        Longitudinal relaxation time ``T1`` in nanoseconds (0 or inf = none).
    t2_ns : float
        Transverse dephasing time ``T2`` in nanoseconds (0 or inf = none).

    Returns
    -------
    tuple of (float, float, float)
        ``(p_x, p_y, p_z)`` suitable for Stim's ``PAULI_CHANNEL_1``.
    """
    if dt_ns <= 0.0:
        return (0.0, 0.0, 0.0)

    if t1_ns > 0.0 and not math.isinf(t1_ns):
        e1 = math.exp(-dt_ns / t1_ns)
        px = 0.25 * (1.0 - e1)
        py = px
    else:
        px = 0.0
        py = 0.0

    if t2_ns > 0.0 and not math.isinf(t2_ns):
        e2 = math.exp(-dt_ns / t2_ns)
        pz = max(0.0, 0.5 * (1.0 - e2) - px)
    else:
        pz = 0.0

    return (px, py, pz)
