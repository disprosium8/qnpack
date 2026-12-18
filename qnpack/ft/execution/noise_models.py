"""NetSquid channels for the FT profile's per-gate Pauli probabilities.

The one-qubit probability is the total weight of X, Y and Z. A CNOT
requires a joint draw over 15 Paulis, including correlated faults.
"""

from netsquid.components.models.qerrormodels import QuantumErrorModel
from netsquid.qubits import operators as ops, qubitapi as qapi
from netsquid.util import simtools


class BitFlipNoiseModel(QuantumErrorModel):
    """An X fault after initialization or before Z measurement."""

    def __init__(self, flip_prob: float):
        super().__init__()
        if not 0 <= flip_prob <= 1:
            raise ValueError("flip_prob must be in [0, 1]")
        self.properties["flip_prob"] = flip_prob

    def error_operation(self, qubits, delta_time=0, **kwargs):
        p = self.properties["flip_prob"]
        if not p:
            return
        rng = simtools.get_random_state()
        for qubit in qubits:
            if qubit is not None and rng.random_sample() < p:
                qapi.operate(qubit, ops.X)


class _DepolarNoiseModel(QuantumErrorModel):
    def __init__(self, depolar_prob: float):
        super().__init__()
        if not 0 <= depolar_prob <= 1:
            raise ValueError("depolar_prob must be in [0, 1]")
        self.properties["depolar_prob"] = depolar_prob


class SingleQubitDepolarNoiseModel(_DepolarNoiseModel):
    """Apply each of X, Y and Z with probability p/3."""

    def error_operation(self, qubits, delta_time=0, **kwargs):
        p = self.properties["depolar_prob"]
        if not p:
            return
        weights = (1 - p, p / 3, p / 3, p / 3)
        for qubit in qubits:
            if qubit is not None:
                qapi.apply_pauli_noise(qubit, weights)


_PAULIS = (ops.I, ops.X, ops.Y, ops.Z)
_TWO_QUBIT_PAULIS = tuple(
    (a, b) for a in _PAULIS for b in _PAULIS if a is not ops.I or b is not ops.I
)


class TwoQubitDepolarNoiseModel(_DepolarNoiseModel):
    """Apply each nonidentity Pauli pair with probability p/15."""

    def error_operation(self, qubits, delta_time=0, **kwargs):
        p = self.properties["depolar_prob"]
        if not p:
            return
        rng = simtools.get_random_state()
        live = [q for q in qubits if q is not None]
        for i in range(0, len(live) - 1, 2):
            if rng.random_sample() >= p:
                continue
            a, b = _TWO_QUBIT_PAULIS[rng.randint(15)]
            if a is not ops.I:
                qapi.operate(live[i], a)
            if b is not ops.I:
                qapi.operate(live[i + 1], b)

        # Preserve the legacy channel on a lone surviving operand.
        if len(live) % 2:
            qapi.apply_pauli_noise(live[-1], (1 - p, p / 3, p / 3, p / 3))
