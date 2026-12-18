"""
distributed.py
--------------
Distributed ancilla-corridor lattice surgery layout across two QPUs.

Partitions the three-patch ``AncillaCorridorLayout(d, gap=0)`` (`C-A-T`
L-shaped layout) across two quantum processors:

- **QPU_A** hosts both the **Control** (``control``) and **Ancilla**
  (``ancilla``) surface-code patches, plus their local ZZ-merge seam
  ancillas and communication qubits.
- **QPU_B** hosts the **Target** (``target``) surface-code patch, plus
  communication qubits.

Under this partitioning:
- The **ZZ merge** (``control ↔ ancilla``) is executed **locally** on
  ``QPU_A`` using standard local ancilla qubits (0 EPR pairs required).
- The **XX merge** (``ancilla ↔ target``) spans the inter-QPU boundary
  between the right smooth edge of ``ancilla`` on ``QPU_A`` and the left
  smooth edge of ``target`` on ``QPU_B``. Each cross-QPU check uses one
  communication qubit per node and one Bell pair per syndrome round.

Qubit allocation (d=3, straight seam)
------------------------------------
- **QPU_A** (``4d² + 2d - 2 = 40`` qubits):
  - Data qubits ``0 .. 2d²-1`` (``0..17``): ``0..8`` control, ``9..17`` ancilla
  - Control patch ancillas ``2d² .. 3d²-2`` (``18..25``)
  - Ancilla patch ancillas ``3d²-1 .. 4d²-3`` (``26..33``)
  - Local ZZ-seam ancillas ``4d²-2 .. 4d²+d-3`` (``34..36``)
  - Communication qubits ``4d²+d-2 .. 4d²+2d-3`` (``37..39``)
- **QPU_B** (``2d² + d - 1 = 20`` qubits):
  - Data qubits ``0 .. d²-1`` (``0..8``): target patch (global ``18..26``)
  - Target patch ancillas ``d² .. 2d²-2`` (``9..16``)
  - Communication qubits ``2d²-1 .. 2d²+d-2`` (``17..19``)

The default staggered seam adds (d-1)//2 temporary data positions before
QPU_A's communication qubits and uses 2d-1 communication qubits per node.
At d=3 this gives 43 and 22 positions. This layout describes positions only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Set, Tuple

from .geometry import Stabilizer
from .surgery import AncillaCorridorLayout


# ═══════════════════════════════════════════════════════════════════════════
# SeamStabilizer dataclass
# ═══════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class SeamStabilizer:
    """A stabilizer spanning the inter-QPU boundary between QPU_A and QPU_B.

    During the ``xx_merge`` phase, each seam stabilizer acts on boundary
    data qubits of the ``ancilla`` patch on ``QPU_A`` and boundary data
    qubits of the ``target`` patch on ``QPU_B``, and is measured using one
    shared Bell pair occupying ``comm_pos_a`` on ``QPU_A`` and
    ``comm_pos_b`` on ``QPU_B``.

    Parameters
    ----------
    name : str
        Canonical stabilizer name in ``AncillaCorridorLayout``
        (e.g. ``'XXM_X_0'``, ``'XXM_Z_0'``).
    stab_type : str
        Pauli type: ``'X'`` or ``'Z'``.
    row : int
        Index along the inter-QPU seam (``0 .. d-1``).
    data_a : tuple[int, ...]
        Local data-qubit indices on ``QPU_A`` (in canonical CNOT order).
    data_b : tuple[int, ...]
        Local data-qubit indices on ``QPU_B`` (in canonical CNOT order).
    global_data_qubits : tuple[int, ...]
        Global data-qubit indices in ``AncillaCorridorLayout``.
    comm_pos_a : int
        Communication qubit position on ``QPU_A``.
    comm_pos_b : int
        Communication qubit position on ``QPU_B``.
    coord : tuple[int, int]
        Global ``(x, y)`` detector coordinate in ``AncillaCorridorLayout``.
    """

    name: str
    stab_type: str
    row: int
    data_a: Tuple[int, ...]
    data_b: Tuple[int, ...]
    global_data_qubits: Tuple[int, ...]
    comm_pos_a: int
    comm_pos_b: int
    coord: Tuple[int, int] = (0, 0)

    @property
    def stype(self) -> str:
        """Alias for ``stab_type`` matching ``Stabilizer.stype``."""
        return self.stab_type

    @property
    def weight(self) -> int:
        """Total number of data qubits in the stabilizer support."""
        return len(self.data_a) + len(self.data_b)

    @property
    def data_pos_a(self) -> int:
        """First boundary data qubit index on ``QPU_A``."""
        return self.data_a[0]

    @property
    def data_pos_b(self) -> int:
        """First boundary data qubit index on ``QPU_B``."""
        return self.data_b[0]


# ═══════════════════════════════════════════════════════════════════════════
# DistributedSurgeryLayout class
# ═══════════════════════════════════════════════════════════════════════════

class DistributedSurgeryLayout:
    """Two-QPU partitioning of ``AncillaCorridorLayout(d, gap=0)``.

    ``QPU_A`` holds ``control`` and ``ancilla`` plus their local ZZ-merge
    seam ancillas. ``QPU_B`` holds ``target``. Each also has communication
    qubits determined by the seam geometry.

    Parameters
    ----------
    d : int
        Code distance (odd integer >= 3).
    seam_mode : {'staggered', 'straight'}
        Inter-QPU XX-merge seam geometry (default ``'staggered'``):

        - ``'staggered'`` (Shalby et al., arXiv:2503.04968v1, Fig. 6):
          places the ``(d - 1) // 2`` odd-row left-boundary data qubits of
          ``target`` on the ``QPU_A`` side of the inter-QPU cut during
          ``xx_merge``, converting every weight-4 cross-QPU check from a
          2–2 split into a 3–1 or 1–3 split with ``min(|D_A|, |D_B|) == 1``
          (eliminating weight-2 EPR hook errors) and ordering the 3-qubit
          side via the orthogonal ИZ schedule.
        - ``'straight'``: 2–2 vertical cut between ``ancilla`` right column
          and ``target`` left column (``d`` cross-QPU checks).
    """

    def __init__(self, d: int, seam_mode: str = "staggered"):
        if d < 3 or d % 2 == 0:
            raise ValueError(f"distance must be odd >= 3, got {d}")
        if seam_mode not in ("staggered", "straight"):
            raise ValueError(
                f"seam_mode must be 'staggered' or 'straight', got {seam_mode!r}"
            )

        self._d = d
        self._seam_mode = seam_mode
        self._corridor = AncillaCorridorLayout(d, gap=0)

        self._num_data_a = 2 * d * d
        self._num_data_b = d * d
        self._target_global_offset = 2 * d * d

        # Build local stabilizer table for QPU_A:
        #   - control patch stabilizers (d^2 - 1)
        #   - ancilla patch stabilizers (d^2 - 1)
        #   - local ZZ-seam stabilizers (d)
        self._local_stabs_a: List[Stabilizer] = []
        self._local_stab_idx_by_name_a: Dict[str, int] = {}
        next_anc_a = self._num_data_a

        for s in (
            self._corridor.patch_stabilizers("control")
            + self._corridor.patch_stabilizers("ancilla")
            + self._corridor.zz_seam_stabilizers()
        ):
            local_stab = Stabilizer(
                name=s.name,
                stab_type=s.stab_type,
                ancilla_index=next_anc_a,
                data_qubits=tuple(s.data_qubits),  # global == local on QPU_A
                coord=s.coord,
            )
            self._local_stab_idx_by_name_a[s.name] = len(self._local_stabs_a)
            self._local_stabs_a.append(local_stab)
            next_anc_a += 1

        self._num_ancilla_a = next_anc_a - self._num_data_a

        # Staggered target boundary data positions hosted on QPU_A during xx_merge
        if seam_mode == "staggered":
            stag_global = self._corridor.xx_staggered_target_qubits()
            self._staggered_target_positions_b: List[int] = [
                q - self._target_global_offset for q in stag_global
            ]
            self._staggered_data_positions_a: List[int] = list(
                range(next_anc_a, next_anc_a + len(stag_global))
            )
            self._global_to_stag_pos_a: Dict[int, int] = {
                g: pos_a
                for g, pos_a in zip(stag_global, self._staggered_data_positions_a)
            }
            next_anc_a += len(stag_global)
        else:
            self._staggered_target_positions_b = []
            self._staggered_data_positions_a = []
            self._global_to_stag_pos_a = {}

        splits = self._corridor.xx_cross_qpu_stabilizer_splits(
            seam_mode=seam_mode
        )
        num_comm = len(splits)
        self._num_comm = num_comm
        self._comm_positions_a = list(range(next_anc_a, next_anc_a + num_comm))
        self._num_qubits_a = next_anc_a + num_comm

        # Build local stabilizer table for QPU_B:
        #   - target patch stabilizers (d^2 - 1) with local data indices 0..d^2-1
        self._local_stabs_b: List[Stabilizer] = []
        self._local_stab_idx_by_name_b: Dict[str, int] = {}
        next_anc_b = self._num_data_b

        for s in self._corridor.patch_stabilizers("target"):
            local_dq = tuple(
                q - self._target_global_offset for q in s.data_qubits
            )
            local_stab = Stabilizer(
                name=s.name,
                stab_type=s.stab_type,
                ancilla_index=next_anc_b,
                data_qubits=local_dq,
                coord=s.coord,
            )
            self._local_stab_idx_by_name_b[s.name] = len(self._local_stabs_b)
            self._local_stabs_b.append(local_stab)
            next_anc_b += 1

        self._num_ancilla_b = next_anc_b - self._num_data_b
        self._comm_positions_b = list(range(next_anc_b, next_anc_b + num_comm))
        self._num_qubits_b = next_anc_b + num_comm

        # Boundary data qubit positions along the inter-QPU XX seam:
        #   QPU_A: right column of ancilla patch (local indices d^2 + r*d + (d-1))
        #   QPU_B: left column of target patch (local indices r*d)
        self._boundary_data_a = [
            d * d + r * d + (d - 1) for r in range(d)
        ]
        self._boundary_data_b = [r * d for r in range(d)]

        # Build cross-QPU XX seam stabilizers
        self._xx_seam_stabilizers: List[SeamStabilizer] = []
        for idx, (s, da_global, db_global) in enumerate(splits):
            data_a = tuple(
                q if q < self._target_global_offset else self._global_to_stag_pos_a[q]
                for q in da_global
            )
            data_b = tuple(
                q - self._target_global_offset for q in db_global
            )
            self._xx_seam_stabilizers.append(
                SeamStabilizer(
                    name=s.name,
                    stab_type=s.stab_type,
                    row=idx,
                    data_a=data_a,
                    data_b=data_b,
                    global_data_qubits=tuple(s.data_qubits),
                    comm_pos_a=self._comm_positions_a[idx],
                    comm_pos_b=self._comm_positions_b[idx],
                    coord=s.coord,
                )
            )

        # Precompute active local stabilizer index lists per phase
        seam_names_xx = {ss.name for ss in self._xx_seam_stabilizers}
        self._active_indices_a: Dict[str, List[int]] = {}
        self._active_indices_b: Dict[str, List[int]] = {}
        for phase in ("idle", "zz_merge", "xx_merge"):
            phase_seam = seam_names_xx if phase == "xx_merge" else set()
            phase_names = {
                s.name for s in self._corridor.stabilizers_for_phase(phase)
            } - phase_seam
            self._active_indices_a[phase] = [
                i for i, s in enumerate(self._local_stabs_a)
                if s.name in phase_names
            ]
            self._active_indices_b[phase] = [
                i for i, s in enumerate(self._local_stabs_b)
                if s.name in phase_names
            ]

        # Single-patch stabilizer index sets for deactivated-check queries
        idle_set_a = set(self._active_indices_a["idle"])
        idle_set_b = set(self._active_indices_b["idle"])
        self._deactivated_a_zz: Set[int] = (
            idle_set_a - set(self._active_indices_a["zz_merge"])
        )
        self._deactivated_a_xx: Set[int] = (
            idle_set_a - set(self._active_indices_a["xx_merge"])
        )
        self._deactivated_b_zz: Set[int] = (
            idle_set_b - set(self._active_indices_b["zz_merge"])
        )
        self._deactivated_b_xx: Set[int] = (
            idle_set_b - set(self._active_indices_b["xx_merge"])
        )

    # ── Public properties ──────────────────────────────────────────────

    @property
    def d(self) -> int:
        """Code distance."""
        return self._d

    @property
    def distance(self) -> int:
        """Code distance (alias for :attr:`d`)."""
        return self._d

    @property
    def seam_mode(self) -> str:
        """Cross-QPU XX seam mode (``'staggered'`` or ``'straight'``)."""
        return self._seam_mode

    @property
    def corridor_layout(self) -> AncillaCorridorLayout:
        """Underlying 3-patch ``AncillaCorridorLayout(d, gap=0)``."""
        return self._corridor

    @property
    def num_data_qubits_a(self) -> int:
        """Number of permanent data qubits on ``QPU_A`` (``2d²``: control + ancilla)."""
        return self._num_data_a

    @property
    def num_data_qubits_b(self) -> int:
        """Number of data qubits on ``QPU_B`` (``d²``: target)."""
        return self._num_data_b

    @property
    def num_ancilla_qubits_a(self) -> int:
        """Number of local syndrome ancilla qubits on ``QPU_A`` (``2d² + d - 2``)."""
        return self._num_ancilla_a

    @property
    def num_ancilla_qubits_b(self) -> int:
        """Number of local syndrome ancilla qubits on ``QPU_B`` (``d² - 1``)."""
        return self._num_ancilla_b

    @property
    def num_comm_qubits(self) -> int:
        """Number of communication qubits per QPU (``2d - 1`` staggered, ``d`` straight)."""
        return self._num_comm

    @property
    def num_qubits_a(self) -> int:
        """Total qubits on ``QPU_A``."""
        return self._num_qubits_a

    @property
    def num_qubits_b(self) -> int:
        """Total qubits on ``QPU_B``."""
        return self._num_qubits_b

    @property
    def staggered_data_positions_a(self) -> List[int]:
        """Temporary ``QPU_A`` positions hosting staggered ``target`` boundary qubits during ``xx_merge``."""
        return list(self._staggered_data_positions_a)

    @property
    def staggered_target_positions_b(self) -> List[int]:
        """``QPU_B`` local positions of staggered ``target`` boundary qubits moved to ``QPU_A`` during ``xx_merge``."""
        return list(self._staggered_target_positions_b)

    @property
    def comm_positions_a(self) -> List[int]:
        """Communication qubit positions on ``QPU_A``."""
        return list(self._comm_positions_a)

    @property
    def comm_positions_b(self) -> List[int]:
        """Communication qubit positions on ``QPU_B``."""
        return list(self._comm_positions_b)

    @property
    def local_stabilizers_a(self) -> List[Stabilizer]:
        """All local stabilizers on ``QPU_A`` (control, ancilla, and ZZ-merge)."""
        return list(self._local_stabs_a)

    @property
    def local_stabilizers_b(self) -> List[Stabilizer]:
        """All local stabilizers on ``QPU_B`` (target)."""
        return list(self._local_stabs_b)

    @property
    def zz_merge_stabilizers_a(self) -> List[Stabilizer]:
        """Local ZZ-merge seam stabilizers on ``QPU_A`` (``d`` checks)."""
        zz_names = {s.name for s in self._corridor.zz_seam_stabilizers()}
        return [s for s in self._local_stabs_a if s.name in zz_names]

    @property
    def zz_seam_stabilizers(self) -> List[SeamStabilizer]:
        """Cross-QPU ZZ seam stabilizers (empty because ZZ merge is local to ``QPU_A``)."""
        return []

    @property
    def xx_seam_stabilizers(self) -> List[SeamStabilizer]:
        """Cross-QPU XX seam stabilizers between ``QPU_A`` and ``QPU_B``."""
        return list(self._xx_seam_stabilizers)

    @property
    def boundary_data_positions_a(self) -> List[int]:
        """Right-boundary data qubit positions of the ``ancilla`` patch on ``QPU_A``."""
        return list(self._boundary_data_a)

    @property
    def boundary_data_positions_b(self) -> List[int]:
        """Left-boundary data qubit positions of the ``target`` patch on ``QPU_B``."""
        return list(self._boundary_data_b)

    @property
    def deactivated_stabilizers_a_zz(self) -> Set[int]:
        """Indices into ``local_stabilizers_a`` of single-patch checks deactivated during ``zz_merge``."""
        return set(self._deactivated_a_zz)

    @property
    def deactivated_stabilizers_a_xx(self) -> Set[int]:
        """Indices into ``local_stabilizers_a`` of single-patch checks deactivated during ``xx_merge``."""
        return set(self._deactivated_a_xx)

    @property
    def deactivated_stabilizers_b_zz(self) -> Set[int]:
        """Indices into ``local_stabilizers_b`` of single-patch checks deactivated during ``zz_merge``."""
        return set(self._deactivated_b_zz)

    @property
    def deactivated_stabilizers_b_xx(self) -> Set[int]:
        """Indices into ``local_stabilizers_b`` of single-patch checks deactivated during ``xx_merge``."""
        return set(self._deactivated_b_xx)

    # ── Phase queries ──────────────────────────────────────────────────

    def active_data_positions(self, node: str, phase: str) -> List[int]:
        """Return active data qubit positions on ``node`` (``'a'`` or ``'b'``) during ``phase``."""
        if phase not in ("idle", "zz_merge", "xx_merge"):
            raise ValueError(
                f"phase must be 'idle', 'zz_merge', or 'xx_merge', got {phase!r}"
            )
        if node == "a":
            base = list(range(self._num_data_a))
            if phase == "xx_merge" and self._staggered_data_positions_a:
                base.extend(self._staggered_data_positions_a)
            return base
        if node == "b":
            if phase == "xx_merge" and self._staggered_target_positions_b:
                stag_set = set(self._staggered_target_positions_b)
                return [q for q in range(self._num_data_b) if q not in stag_set]
            return list(range(self._num_data_b))
        raise ValueError(f"node must be 'a' or 'b', got {node!r}")

    def active_stabilizers_a(self, phase: str) -> List[int]:
        """Return indices into ``local_stabilizers_a`` active during ``phase``."""
        if phase not in self._active_indices_a:
            raise ValueError(
                f"phase must be 'idle', 'zz_merge', or 'xx_merge', got {phase!r}"
            )
        return list(self._active_indices_a[phase])

    def active_stabilizers_b(self, phase: str) -> List[int]:
        """Return indices into ``local_stabilizers_b`` active during ``phase``."""
        if phase not in self._active_indices_b:
            raise ValueError(
                f"phase must be 'idle', 'zz_merge', or 'xx_merge', got {phase!r}"
            )
        return list(self._active_indices_b[phase])

    def active_local_stabilizers_a(self, phase: str) -> List[Stabilizer]:
        """Return the ``Stabilizer`` objects active locally on ``QPU_A`` during ``phase``."""
        return [self._local_stabs_a[i] for i in self.active_stabilizers_a(phase)]

    def active_local_stabilizers_b(self, phase: str) -> List[Stabilizer]:
        """Return the ``Stabilizer`` objects active locally on ``QPU_B`` during ``phase``."""
        return [self._local_stabs_b[i] for i in self.active_stabilizers_b(phase)]

    def seam_stabilizers_for_phase(self, phase: str) -> List[SeamStabilizer]:
        """Return the cross-QPU ``SeamStabilizer`` list active during ``phase``."""
        if phase in ("idle", "zz_merge"):
            return []
        if phase == "xx_merge":
            return list(self._xx_seam_stabilizers)
        raise ValueError(
            f"phase must be 'idle', 'zz_merge', or 'xx_merge', got {phase!r}"
        )

    # ── Patch & coordinate mapping helpers ─────────────────────────────

    def patch_data_qubits_a(self, patch: str) -> List[int]:
        """Return local data-qubit indices on ``QPU_A`` for ``'control'`` or ``'ancilla'``."""
        if patch not in ("control", "ancilla"):
            raise ValueError(
                f"QPU_A only hosts 'control' and 'ancilla', got {patch!r}"
            )
        return self._corridor.patch_data_qubits(patch)

    def patch_data_qubits_b(self) -> List[int]:
        """Return local data-qubit indices on ``QPU_B`` for ``'target'`` (``0 .. d²-1``)."""
        return list(range(self._num_data_b))

    def logical_z_support_local(self, patch: str) -> Tuple[int, ...]:
        """Return QPU-local data qubit indices for logical ``Z`` of ``patch``."""
        global_supp = self._corridor.logical_z_support(patch)
        if patch in ("control", "ancilla"):
            return global_supp
        if patch == "target":
            return tuple(q - self._target_global_offset for q in global_supp)
        raise ValueError(f"Unknown patch {patch!r}")

    def logical_x_support_local(self, patch: str) -> Tuple[int, ...]:
        """Return QPU-local data qubit indices for logical ``X`` of ``patch``."""
        global_supp = self._corridor.logical_x_support(patch)
        if patch in ("control", "ancilla"):
            return global_supp
        if patch == "target":
            return tuple(q - self._target_global_offset for q in global_supp)
        raise ValueError(f"Unknown patch {patch!r}")

    def local_to_global_data_a(self, q_local: int) -> int:
        """Map a local data-qubit index on ``QPU_A`` to its global corridor index."""
        if 0 <= q_local < self._num_data_a:
            return q_local
        if q_local in self._stag_pos_a_to_global:
            return self._stag_pos_a_to_global[q_local]
        raise ValueError(f"Invalid QPU_A data qubit index {q_local}")

    def local_to_global_data_b(self, q_local: int) -> int:
        """Map a local data-qubit index on ``QPU_B`` to its global corridor index."""
        if not (0 <= q_local < self._num_data_b):
            raise ValueError(f"Invalid QPU_B data qubit index {q_local}")
        return self._target_global_offset + q_local

    def combine_global_data_outcomes(
        self,
        data_a: Dict[int, int],
        data_b: Dict[int, int],
    ) -> Dict[int, int]:
        """Combine local data-qubit measurement outcomes into a global corridor dict."""
        combined: Dict[int, int] = {}
        for q_local, bit in data_a.items():
            combined[self.local_to_global_data_a(q_local)] = int(bit)
        for q_local, bit in data_b.items():
            combined[self.local_to_global_data_b(q_local)] = int(bit)
        return combined

    # ── Pretty printing ────────────────────────────────────────────────

    def print_layout(self) -> None:
        """Print a summary of the distributed corridor surgery layout."""
        d = self._d
        print(f"Distributed Corridor Surgery Layout (d={d}, gap=0, seam_mode={self._seam_mode!r})")
        print("=" * 64)
        print(f"QPU_A (control + ancilla): {self.num_qubits_a} qubits")
        print(f"  Data qubits:    {self.num_data_qubits_a} (0..{self.num_data_qubits_a - 1})")
        print(f"  Local ancillas: {self.num_ancilla_qubits_a} ({self.num_data_qubits_a}..{self.num_data_qubits_a + self.num_ancilla_qubits_a - 1})")
        if self._staggered_data_positions_a:
            print(f"  Staggered data: {len(self._staggered_data_positions_a)} {self._staggered_data_positions_a}")
        print(f"  Comm qubits:    {self.num_comm_qubits} {self._comm_positions_a}")
        print(f"QPU_B (target):            {self.num_qubits_b} qubits")
        print(f"  Data qubits:    {self.num_data_qubits_b} (0..{self.num_data_qubits_b - 1}, global {self._target_global_offset}..{self._target_global_offset + self.num_data_qubits_b - 1})")
        print(f"  Local ancillas: {self.num_ancilla_qubits_b} ({self.num_data_qubits_b}..{self.num_data_qubits_b + self.num_ancilla_qubits_b - 1})")
        print(f"  Comm qubits:    {self.num_comm_qubits} {self._comm_positions_b}")
        print()
        print("Local ZZ merge on QPU_A (control ↔ ancilla, 0 EPR pairs):")
        for s in self.zz_merge_stabilizers_a:
            print(f"  {s.name} ({s.stab_type}, wt-{s.weight}): data={s.data_qubits}, anc={s.ancilla_index}")
        print()
        print(f"Cross-QPU XX merge seam ({self._seam_mode}, ancilla on QPU_A ↔ target on QPU_B):")
        print(f"  QPU_A boundary data (ancilla right col): {self._boundary_data_a}")
        print(f"  QPU_B boundary data (target left col):   {self._boundary_data_b}")
        for ss in self._xx_seam_stabilizers:
            print(
                f"  {ss.name} ({ss.stab_type}, wt-{ss.weight}): "
                f"data_a={ss.data_a} data_b={ss.data_b} "
                f"comm_a={ss.comm_pos_a} comm_b={ss.comm_pos_b}"
            )
