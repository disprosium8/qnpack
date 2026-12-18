"""Deterministic CNOT layering for syndrome extraction."""

from typing import List, Sequence, Set, Tuple


def partition_conflict_free(
    pairs: Sequence[Tuple[int, int]],
) -> List[List[Tuple[int, int]]]:
    """Partition CNOT pairs into conflict-free layers (greedy first-fit).

    Each returned layer contains pairs in which no qubit index appears
    more than once, so every layer can be executed in parallel.

    Use only for a reorderable syndrome substep. First-fit scans pairs
    in input order, but a later pair may execute in an earlier layer.
    Both backends must use the *same* partitioning, because the number
    of layers determines how many times idle depolarisation is applied
    to the spectator data qubits.  For ``d >= 5`` some sub-round steps
    genuinely do conflict (two same-type stabilisers sharing a data
    qubit), so the layer counts are greater than one and the two
    simulators would otherwise disagree on the idle-noise budget.

    Parameters
    ----------
    pairs : sequence of (int, int)
        CNOT ``(control, target)`` pairs.

    Returns
    -------
    list[list[tuple[int, int]]]
        Each inner list is a conflict-free set of CNOT pairs.
    """
    if not pairs:
        return []

    layers: List[List[Tuple[int, int]]] = []
    layer_qubits: List[Set[int]] = []

    for pair in pairs:
        placed = False
        for li, layer in enumerate(layers):
            if pair[0] not in layer_qubits[li] and pair[1] not in layer_qubits[li]:
                layer.append(pair)
                layer_qubits[li].add(pair[0])
                layer_qubits[li].add(pair[1])
                placed = True
                break
        if not placed:
            layers.append([pair])
            layer_qubits.append({pair[0], pair[1]})

    return layers
