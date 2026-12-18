"""Resolve DQC hardware descriptions without creating processors or simulation state."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from types import MappingProxyType

from qnpack.common.config import Config
from qnpack.dqc.config import SWEEP_PARAMS
from qnpack.ft.execution.program import OPCODES
from qnpack.ft.hardware import PhysicalProfile


PAULI = PhysicalProfile.gate_probability_convention
DEPOLAR = "depolarizing_mixture_weight"
_SWEEP_FIELDS = dict(SWEEP_PARAMS)
_PROFILE_FIELDS = {
    "t1_ns": "memory.T1", "t2_ns": "memory.T2",
    "init_ns": "durations_ns.init", "single_qubit_ns": "durations_ns.single_qubit",
    "cnot_ns": "durations_ns.cnot", "measure_ns": "durations_ns.measure",
    "one_q_error": "gates.one_q_error", "two_q_error": "gates.two_q_error",
    "reset_error": "gates.reset_error", "measurement_error": "gates.measurement_error",
    "emission_fidelity": "emission.fidelity", "collection_efficiency": "emission.collection_efficiency",
}


def _digest(data):
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _mapping(value, path, *, required=(), optional=()):
    if not isinstance(value, Mapping):
        raise ValueError(f"{path} must be a mapping")
    for key in value:
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{path} requires nonempty string keys, got {key!r}")
        if required and key not in required and key not in optional:
            raise ValueError(f"Unknown field {path}.{key}")
    for key in required:
        if key not in value:
            raise ValueError(f"Missing {path}.{key}")
    return value


def _number(value, path, *, probability=False):
    # PyYAML can parse scientific notation such as 1e15 as a string.
    try:
        if isinstance(value, bool):
            raise ValueError
        result = float(value)
        if not math.isfinite(result) or result < 0 or (probability and result > 1):
            raise ValueError
    except (TypeError, ValueError, OverflowError) as exc:
        domain = "a probability in [0, 1]" if probability else "finite nonnegative ns"
        raise ValueError(f"{path} must be {domain}, got {value!r}") from exc
    return result or 0.0  # Normalize signed zero for stable hashes.


@dataclass(frozen=True, slots=True, kw_only=True)
class HardwareProfile:
    """Effective local physics. Gate probabilities have the named convention."""

    name: str
    gate_noise_model: str
    parallel: bool
    memory_model: str
    t1_ns: float
    t2_ns: float
    one_q_error: float
    two_q_error: float
    reset_error: float
    measurement_error: float
    init_ns: float
    single_qubit_ns: float
    cnot_ns: float
    measure_ns: float
    emission_fidelity: float
    collection_efficiency: float

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Expected a nonempty profile name")
        if type(self.parallel) is not bool:
            raise ValueError(f"{self.name}.gates.parallel must be boolean")
        if self.memory_model != "T1T2NoiseModel":
            raise ValueError(f"{self.name}: unsupported memory model {self.memory_model!r}")
        if self.gate_noise_model not in (PAULI, DEPOLAR):
            raise ValueError(f"{self.name}: unsupported gate noise model {self.gate_noise_model!r}")
        for key, field in _PROFILE_FIELDS.items():
            value = _number(getattr(self, key), f"{self.name}.{field}",
                            probability=not key.endswith("_ns"))
            object.__setattr__(self, key, value)
        if self.t1_ns and self.t2_ns > self.t1_ns:
            raise ValueError(f"{self.name}.memory requires T2 <= T1")
        if self.emission_fidelity < .25:
            raise ValueError(f"{self.name}.emission.fidelity must be in [0.25, 1]")

    @property
    def profile_hash(self) -> str:
        """Content identity independent of catalog naming and YAML ordering."""
        values = asdict(self)
        del values["name"]
        return _digest(values)

    def as_ft_profile(self, *, formalism="STAB", required_operations=()) -> PhysicalProfile:
        """Project only compatible local STAB channels. Never convert legacy rates."""
        if formalism != "STAB":
            raise ValueError(f"{self.name}: native FT requires STAB, got {formalism!r}")
        missing = set(required_operations) - OPCODES
        if missing:
            raise ValueError(f"{self.name}: unsupported native FT instructions {sorted(missing)}")
        if self.gate_noise_model != PAULI or not self.parallel:
            raise ValueError(f"{self.name}: native FT requires parallel gates and {PAULI}")
        # An instantaneous round can lose measurement records in the native
        # scheduler. Only the standalone untimed reference bypasses that path.
        if not (self.single_qubit_ns or self.cnot_ns or self.measure_ns):
            raise ValueError(f"{self.name}.durations_ns: native FT requires a timed syndrome round")
        return PhysicalProfile(
            t1_ns=self.t1_ns, t2_ns=self.t2_ns, p_1q=self.one_q_error,
            p_2q=self.two_q_error, p_meas=self.measurement_error, p_reset=self.reset_error,
            dur_init_ns=self.init_ns, dur_h_ns=self.single_qubit_ns,
            dur_1q_ns=self.single_qubit_ns, dur_cnot_ns=self.cnot_ns, dur_meas_ns=self.measure_ns,
        )


def _named_profile(name, raw):
    path = f"hardware.profiles.{name}"
    raw = _mapping(raw, path, required=("memory", "gates", "durations_ns", "emission"))
    memory = _mapping(raw["memory"], f"{path}.memory", required=("model", "T1", "T2"))
    gates = _mapping(raw["gates"], f"{path}.gates", required=(
        "noise_model", "parallel", "one_q_error", "two_q_error", "reset_error", "measurement_error",
    ))
    times = _mapping(raw["durations_ns"], f"{path}.durations_ns",
                     required=("init", "single_qubit", "cnot", "measure"))
    emission = _mapping(raw["emission"], f"{path}.emission",
                        required=("fidelity", "collection_efficiency"))
    if gates["noise_model"] != PAULI:
        raise ValueError(f"{path}.gates.noise_model must be {PAULI} in schema 1")
    profile = HardwareProfile(
        name=name, gate_noise_model=gates["noise_model"], parallel=gates["parallel"],
        memory_model=memory["model"], t1_ns=memory["T1"], t2_ns=memory["T2"],
        one_q_error=gates["one_q_error"], two_q_error=gates["two_q_error"],
        reset_error=gates["reset_error"], measurement_error=gates["measurement_error"],
        init_ns=times["init"], single_qubit_ns=times["single_qubit"],
        cnot_ns=times["cnot"], measure_ns=times["measure"],
        emission_fidelity=emission["fidelity"], collection_efficiency=emission["collection_efficiency"],
    )
    if bool(profile.t1_ns) != bool(profile.t2_ns):
        raise ValueError(f"{path}.memory must enable T1 and T2 together or set both to zero")
    return profile


def _legacy_profile(params):
    """Mirror QPUNodeBuilder, including finite 1e15 ns and zero-time reset/readout."""
    try:
        qpu = _mapping(params["qpu"], "qpu", required=(
            "one_q_depolar_prob", "two_q_depolar_prob", "emission_fidelity", "collection_efficiency",
        ), optional=("num_qpu_nodes", "qubits", "emission_duration"))
        if _number(qpu.get("emission_duration", 0), "qpu.emission_duration"):
            raise ValueError("Legacy DQC supports only qpu.emission_duration = 0 ns")
        memory = _mapping(params["memory"], "memory", required=("T1", "T2"), optional=("noise_model",))
        times = _mapping(params["gate_durations"], "gate_durations",
                         required=("one_q_gate_duration", "two_q_gate_duration"))
        return HardwareProfile(
            name="legacy_dqc", gate_noise_model=DEPOLAR, parallel=False,
            memory_model=memory.get("noise_model", "T1T2NoiseModel"),
            t1_ns=memory["T1"], t2_ns=memory["T2"],
            one_q_error=qpu["one_q_depolar_prob"], two_q_error=qpu["two_q_depolar_prob"],
            reset_error=0, measurement_error=0, init_ns=0, measure_ns=0,
            single_qubit_ns=times["one_q_gate_duration"], cnot_ns=times["two_q_gate_duration"],
            emission_fidelity=qpu["emission_fidelity"], collection_efficiency=qpu["collection_efficiency"],
        )
    except KeyError as exc:
        raise ValueError(f"Missing legacy DQC parameter {exc.args[0]}") from exc


@dataclass(frozen=True, slots=True)
class HardwareProfileCatalog:
    """Immutable catalog snapshot. Resolve all assignments against topology before use."""

    profiles: Mapping[str, HardwareProfile]
    assignments: Mapping[str, str]
    default_profile: str | None
    legacy: bool = False

    def __post_init__(self):
        profiles = dict(self.profiles)
        assignments = dict(self.assignments)
        if not profiles or any(not isinstance(profile, HardwareProfile) or key != profile.name
                               for key, profile in profiles.items()):
            raise ValueError("hardware.profiles must contain named profiles")
        if self.default_profile is not None:
            if not isinstance(self.default_profile, str) or self.default_profile not in profiles:
                raise ValueError(f"Unknown hardware.default_profile {self.default_profile!r}")
        for node, name in assignments.items():
            if not isinstance(name, str) or name not in profiles:
                raise ValueError(f"hardware.assignments.{node}: unknown profile {name!r}")
        object.__setattr__(self, "profiles", MappingProxyType(profiles))
        object.__setattr__(self, "assignments", MappingProxyType(assignments))

    def __reduce__(self):
        # DQC workers use spawn. Rebuild read-only mappings in the new process.
        return type(self), (dict(self.profiles), dict(self.assignments), self.default_profile, self.legacy)

    @classmethod
    def from_params(cls, params) -> "HardwareProfileCatalog":
        """Accept a DQC Config or a parsed mapping, after applying sweep overrides."""
        params = _mapping(params._munch if isinstance(params, Config) else params, "parameters")
        for key in params:
            if key in _SWEEP_FIELDS or key.startswith(("hardware.", "qpu.", "gate_durations.", "memory.")):
                raise ValueError(f"Misplaced sweep field {key!r}. Nest it in the appropriate YAML section.")
        logical = params.get("logical", {})
        if isinstance(logical, Mapping) and "hardware_profile_file" in logical:
            raise ValueError("Replace logical.hardware_profile_file with hardware.profiles in parameters.yml")
        for section in ("gate_noise", "noise", "idle_padding"):
            if section in params:
                raise ValueError(f"Standalone FT field {section} is unsupported in DQC. "
                                 "Use hardware.profiles for explicit local channels.")
        if "hardware" not in params:
            profile = _legacy_profile(params)
            return cls({profile.name: profile}, {}, profile.name, legacy=True)

        for section in ("memory", "gate_durations"):
            if section in params:
                raise ValueError(f"Move {section} settings into hardware.profiles")
        for key in _mapping(params.get("qpu", {}), "qpu"):
            if key not in ("num_qpu_nodes", "qubits"):
                raise ValueError(f"Move qpu.{key} into hardware.profiles")

        hw = _mapping(params["hardware"], "hardware", required=("schema_version", "profiles"),
                      optional=("default_profile", "assignments"))
        if type(hw["schema_version"]) is not int or hw["schema_version"] != 1:
            raise ValueError("hardware.schema_version must be 1")
        if "default_profile" in hw and hw["default_profile"] is None:
            raise ValueError("hardware.default_profile must name a profile or be omitted")
        profiles = _mapping(hw["profiles"], "hardware.profiles")
        assignments = _mapping(hw.get("assignments", {}), "hardware.assignments")
        resolved = {}
        for name, value in profiles.items():
            try:
                resolved[name] = _named_profile(name, value)
            except ValueError as exc:
                nodes = [node for node, target in assignments.items() if target == name]
                context = f" for QNode(s) {', '.join(nodes)}" if nodes else ""
                raise ValueError(f"Invalid hardware.profiles.{name}{context}: {exc}") from exc
        return cls(resolved, assignments, hw.get("default_profile"))

    def resolve(self, topology_node_id: str) -> HardwareProfile:
        name = self.assignments.get(topology_node_id, self.default_profile)
        if name is None:
            raise ValueError(f"hardware.assignments: no profile for QNode {topology_node_id!r} "
                             "and no default_profile")
        return self.profiles[name]

    @property
    def catalog_hash(self) -> str:
        return _digest({
            "schema_version": 0 if self.legacy else 1,
            "profiles": {k: v.profile_hash for k, v in self.profiles.items()},
            "assignments": dict(self.assignments), "default_profile": self.default_profile,
        })
