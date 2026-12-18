"""
geometry.py
-----------
Generalized rotated surface code stabilizer definitions for arbitrary
odd code distance d.

Provides the ``SurfaceCodeLayout`` class that computes the full lattice
geometry—data qubit coordinates, stabilizer definitions, ancilla
assignments, CNOT schedules, and logical operator supports—from the
single parameter ``distance``.

Also provides ``LatticeSurgeryLayout`` which composes two
``SurfaceCodeLayout`` patches and adds merge-boundary stabilisers
for intra-QPU lattice surgery using the **sequential ZZ+XX** approach
(v3): a ZZ merge along Z-boundaries followed by an XX merge along
X-boundaries.  No patch rotation is required.

Layout (d=3 example)
--------------------
Data qubits (indices 0–8) on a 3×3 grid at even coordinates::

        col 0    col 2    col 4
    row 0:  0 ─────── 1 ─────── 2
            │  X_1    │  Z_1    │
    row 2:  3 ─────── 4 ─────── 5
            │  Z_2    │  X_2    │
    row 4:  6 ─────── 7 ─────── 8

Logical operators::

    Logical X  =  X₀ X₃ X₆   (left column)
    Logical Z  =  Z₀ Z₁ Z₂   (top row)

References
----------
- Fowler et al., Phys. Rev. A 86, 032324 (2012).
- Horsman et al., New J. Phys. 14, 123011 (2012).
- Litinski, "A Game of Surface Codes", Quantum 3, 128 (2019).
"""

from dataclasses import dataclass
from typing import Dict, List, Tuple


# ═══════════════════════════════════════════════════════════════════════════
# Stabiliser dataclass
# ═══════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class Stabilizer:
    """A single stabiliser generator.

    Parameters
    ----------
    name : str
        Human-readable label (e.g. ``"X_0"``).
    stab_type : str
        ``"X"`` or ``"Z"``.
    ancilla_index : int
        Processor qubit index for this stabiliser's ancilla.
    data_qubits : tuple[int, ...]
        Ordered data-qubit indices.  For weight-4 stabilisers the order
        encodes the CNOT schedule (NW → NE → SW → SE).
    coord : tuple[int, int]
        (col, row) coordinate of the ancilla in the layout.
    """
    name: str
    stab_type: str
    ancilla_index: int
    data_qubits: Tuple[int, ...]
    coord: Tuple[int, int] = (0, 0)

    @property
    def weight(self) -> int:
        return len(self.data_qubits)


# ═══════════════════════════════════════════════════════════════════════════
# SurfaceCodeLayout class
# ═══════════════════════════════════════════════════════════════════════════

class SurfaceCodeLayout:
    """Generalized rotated surface code layout for arbitrary odd distance d.

    All qubit counts, coordinates, stabilizer definitions, and logical
    operator supports are computed from the single parameter ``distance``.

    Parameters
    ----------
    distance : int
        Code distance (must be odd and >= 3).
    """

    def __init__(self, distance: int):
        if distance < 3 or distance % 2 == 0:
            raise ValueError(f"distance must be odd >= 3, got {distance}")
        self._distance = distance
        self._data_qubit_coords: Dict[int, Tuple[int, int]] = {}
        self._x_stabilizers: List[Stabilizer] = []
        self._z_stabilizers: List[Stabilizer] = []
        self._logical_x_support: Tuple[int, ...] = ()
        self._logical_z_support: Tuple[int, ...] = ()
        self._build()

    # ── Public properties ──────────────────────────────────────────────

    @property
    def distance(self) -> int:
        """Code distance."""
        return self._distance

    @property
    def num_data_qubits(self) -> int:
        """Number of data qubits (d²)."""
        return self._distance ** 2

    @property
    def num_ancillas(self) -> int:
        """Number of ancilla qubits (d² - 1)."""
        return self._distance ** 2 - 1

    @property
    def num_x_ancillas(self) -> int:
        """Number of X-type stabiliser ancillas ((d² - 1) / 2)."""
        return (self._distance ** 2 - 1) // 2

    @property
    def num_z_ancillas(self) -> int:
        """Number of Z-type stabiliser ancillas ((d² - 1) / 2)."""
        return (self._distance ** 2 - 1) // 2

    @property
    def total_qubits(self) -> int:
        """Total qubits: data + ancilla (2d² - 1)."""
        return 2 * self._distance ** 2 - 1

    @property
    def data_qubit_coords(self) -> Dict[int, Tuple[int, int]]:
        """Data qubit index → (col, row) coordinate mapping."""
        return dict(self._data_qubit_coords)

    @property
    def x_stabilizers(self) -> List[Stabilizer]:
        """List of X-type stabiliser generators."""
        return list(self._x_stabilizers)

    @property
    def z_stabilizers(self) -> List[Stabilizer]:
        """List of Z-type stabiliser generators."""
        return list(self._z_stabilizers)

    @property
    def all_stabilizers(self) -> List[Stabilizer]:
        """All stabiliser generators (X first, then Z)."""
        return self._x_stabilizers + self._z_stabilizers

    @property
    def logical_x_support(self) -> Tuple[int, ...]:
        """Data qubit indices forming the logical X operator (left column)."""
        return self._logical_x_support

    @property
    def logical_z_support(self) -> Tuple[int, ...]:
        """Data qubit indices forming the logical Z operator (top row)."""
        return self._logical_z_support

    # ── Helper methods ─────────────────────────────────────────────────

    def ancilla_indices(self) -> List[int]:
        """Return sorted list of all ancilla qubit indices."""
        return [s.ancilla_index for s in self.all_stabilizers]

    def x_ancilla_indices(self) -> List[int]:
        """Return list of X-ancilla qubit indices."""
        return [s.ancilla_index for s in self._x_stabilizers]

    def z_ancilla_indices(self) -> List[int]:
        """Return list of Z-ancilla qubit indices."""
        return [s.ancilla_index for s in self._z_stabilizers]

    def data_qubit_indices(self) -> List[int]:
        """Return sorted list of data qubit indices (0..d²-1)."""
        return list(range(self.num_data_qubits))

    def get_stabilizer_by_ancilla(self, ancilla_idx: int) -> Stabilizer:
        """Look up a stabiliser by its ancilla index."""
        for stab in self.all_stabilizers:
            if stab.ancilla_index == ancilla_idx:
                return stab
        raise KeyError(f"No stabiliser with ancilla index {ancilla_idx}")

    def print_layout(self) -> None:
        """Pretty-print the surface code layout to stdout."""
        d = self._distance
        print(f"Distance-{d} Rotated Surface Code Layout")
        print("=" * 60)
        print()
        print(f"Data qubits ({self.num_data_qubits}, index → coordinate):")
        for idx in sorted(self._data_qubit_coords):
            print(f"  d{idx} at {self._data_qubit_coords[idx]}")
        print()
        print(f"Stabilizers ({len(self.all_stabilizers)} total: "
              f"{len(self._x_stabilizers)} X-type + "
              f"{len(self._z_stabilizers)} Z-type):")
        for stab in self.all_stabilizers:
            dq = ", ".join(str(q) for q in stab.data_qubits)
            print(
                f"  {stab.name:6s} ({stab.stab_type}-type, weight-{stab.weight}) "
                f"ancilla={stab.ancilla_index}  data=[{dq}]  coord={stab.coord}"
            )
        print()
        print(f"Logical X support: {list(self._logical_x_support)}")
        print(f"Logical Z support: {list(self._logical_z_support)}")
        print(f"Total qubits: {self.total_qubits} "
              f"(data={self.num_data_qubits}, ancilla={self.num_ancillas})")

    # ── Private build method ───────────────────────────────────────────

    def _build(self) -> None:
        """Compute all coordinates, stabilizers, and logical operators."""
        d = self._distance

        # Step 1: Place data qubits at even coordinates
        for row in range(d):
            for col in range(d):
                index = row * d + col
                self._data_qubit_coords[index] = (2 * col, 2 * row)

        # Step 2 & 3: Build stabilizers (interior + boundary)
        x_stabs_raw: List[Tuple[Tuple[int, int], Tuple[int, ...]]] = []
        z_stabs_raw: List[Tuple[Tuple[int, int], Tuple[int, ...]]] = []

        # Interior faces at (2*fc+1, 2*fr+1) for fc, fr in 0..d-2
        for fr in range(d - 1):
            for fc in range(d - 1):
                coord = (2 * fc + 1, 2 * fr + 1)
                # Weight-4 data qubits:
                #   X-type uses Z-order (NW, NE, SW, SE) so mid-cycle X hooks
                #   propagate to (SW, SE) (horizontal, perpendicular to X_L).
                #   Z-type uses N-order (NW, SW, NE, SE) so mid-cycle Z hooks
                #   propagate to (NE, SE) (vertical, perpendicular to Z_L).
                nw = fr * d + fc
                ne = fr * d + fc + 1
                sw = (fr + 1) * d + fc
                se = (fr + 1) * d + fc + 1

                if (fc + fr) % 2 == 0:
                    # X-type: Z-order
                    x_stabs_raw.append((coord, (nw, ne, sw, se)))
                else:
                    # Z-type: N-order
                    z_stabs_raw.append((coord, (nw, sw, ne, se)))

        # Boundary faces
        # Top boundary: X-type weight-2 stabilizers
        # Virtual face row fr=-1. Parity (fc + (-1)) % 2 = (fc-1) % 2.
        # X-type when parity is 0, i.e., fc is odd.
        for fc in range(d - 1):
            if fc % 2 == 1:
                coord = (2 * fc + 1, 0)
                data = (fc, fc + 1)
                x_stabs_raw.append((coord, data))

        # Bottom boundary: X-type weight-2 stabilizers
        # Virtual face row fr=d-1. Parity (fc + (d-1)) % 2.
        # X-type when parity is 0. Since d is odd, d-1 is even,
        # so fc must be even.
        for fc in range(d - 1):
            if fc % 2 == ((d - 1) % 2):
                coord = (2 * fc + 1, 2 * (d - 1))
                data = ((d - 1) * d + fc, (d - 1) * d + fc + 1)
                x_stabs_raw.append((coord, data))

        # Left boundary: Z-type weight-2 stabilizers
        # Virtual face col fc=-1. Parity ((-1) + fr) % 2.
        # Z-type when parity is 1, i.e., fr is even.
        for fr in range(d - 1):
            if fr % 2 == 0:
                coord = (0, 2 * fr + 1)
                data = (fr * d, (fr + 1) * d)
                z_stabs_raw.append((coord, data))

        # Right boundary: Z-type weight-2 stabilizers
        # Virtual face col fc=d-1. Parity ((d-1) + fr) % 2.
        # Z-type when parity is 1. Since d-1 is even (d odd),
        # fr must be odd.
        for fr in range(d - 1):
            if (fr + d - 1) % 2 == 1:
                coord = (2 * (d - 1), 2 * fr + 1)
                data = (fr * d + d - 1, (fr + 1) * d + d - 1)
                z_stabs_raw.append((coord, data))

        # Step 4: Sort stabilizers by coordinate (row-major) for
        # consistent ordering
        x_stabs_raw.sort(key=lambda x: (x[0][1], x[0][0]))
        z_stabs_raw.sort(key=lambda x: (x[0][1], x[0][0]))

        # Step 5: Assign ancilla indices
        # X-ancillas: d² .. d² + num_x - 1
        # Z-ancillas: d² + num_x .. d² + num_x + num_z - 1
        num_data = d * d
        for i, (coord, data) in enumerate(x_stabs_raw):
            ancilla_idx = num_data + i
            self._x_stabilizers.append(Stabilizer(
                name=f"X_{i}",
                stab_type="X",
                ancilla_index=ancilla_idx,
                data_qubits=data,
                coord=coord,
            ))

        num_x = len(x_stabs_raw)
        for i, (coord, data) in enumerate(z_stabs_raw):
            ancilla_idx = num_data + num_x + i
            self._z_stabilizers.append(Stabilizer(
                name=f"Z_{i}",
                stab_type="Z",
                ancilla_index=ancilla_idx,
                data_qubits=data,
                coord=coord,
            ))

        # Step 6: Logical operators
        self._logical_x_support = tuple(row * d for row in range(d))
        self._logical_z_support = tuple(col for col in range(d))

        # Validate counts
        assert len(self._x_stabilizers) == self.num_x_ancillas, \
            f"Expected {self.num_x_ancillas} X-stabs, got {len(self._x_stabilizers)}"
        assert len(self._z_stabilizers) == self.num_z_ancillas, \
            f"Expected {self.num_z_ancillas} Z-stabs, got {len(self._z_stabilizers)}"


# ═══════════════════════════════════════════════════════════════════════════
# LatticeSurgeryLayout class — Sequential ZZ+XX approach (v3)
# ═══════════════════════════════════════════════════════════════════════════

class LatticeSurgeryLayout:
    """Layout for two surface code patches with ZZ and XX merge stabilisers.

    Implements the **sequential ZZ+XX** lattice surgery approach (v3):
    two same-type merges (ZZ then XX) to realise a logical CNOT without
    patch rotation.

    Composes two ``SurfaceCodeLayout`` instances (control and target)
    with non-overlapping qubit index spaces.  Provides:

    - **ZZ merge stabilisers**: ``d − 1`` weight-2 Z-type stabilisers
      connecting the control's right Z-boundary to the target's left
      Z-boundary.
    - **XX merge stabilisers**: ``d − 1`` weight-2 X-type stabilisers
      connecting the control's bottom X-boundary to the target's bottom
      X-boundary.
    - Phase-aware active stabiliser sets for each merge phase.

    Qubit index layout::

        Control patch:    0 .. 2d²-2
        Target patch:     2d²-1 .. 4d²-3
        ZZ merge ancs:    4d²-2 .. 4d²-2+d-2
        XX merge ancs:    4d²-2+d-1 .. 4d²-2+2d-3

    .. note::
       Routing data qubits were previously allocated between the patches
       and the merge ancillas but were never referenced by any merge
       stabiliser or consumed by the parity computation.  They have been
       removed (Sept 2026) to simplify the qubit index space and reduce
       processor size.  The merge stabilisers connect patch boundary data
       qubits directly.

    Parameters
    ----------
    distance : int
        Code distance (must be odd and >= 3).
    """

    def __init__(self, distance: int):
        self._distance = distance
        self.control = SurfaceCodeLayout(distance)
        self.target = SurfaceCodeLayout(distance)

        # Target patch qubit indices are offset by the control patch size
        self._target_offset = self.control.total_qubits

        # ZZ merge infrastructure
        self._zz_merge_stabilizers: List[Stabilizer] = []
        self._deactivated_control_z: List[Stabilizer] = []
        self._deactivated_target_z: List[Stabilizer] = []

        # XX merge infrastructure
        self._xx_merge_stabilizers: List[Stabilizer] = []
        self._deactivated_control_x: List[Stabilizer] = []
        self._deactivated_target_x: List[Stabilizer] = []

        # Build both merge regions
        self._build_zz_merge()
        self._build_xx_merge()

    # ── Public properties ──────────────────────────────────────────────

    @property
    def distance(self) -> int:
        return self._distance

    @property
    def target_offset(self) -> int:
        """Index offset applied to all target patch qubits."""
        return self._target_offset

    @property
    def zz_merge_ancilla_start(self) -> int:
        """First qubit index for ZZ merge ancillas."""
        return self.control.total_qubits + self.target.total_qubits

    @property
    def xx_merge_ancilla_start(self) -> int:
        """First qubit index for XX merge ancillas."""
        return self.zz_merge_ancilla_start + (self._distance - 1)

    @property
    def num_zz_merge_stabilizers(self) -> int:
        return len(self._zz_merge_stabilizers)

    @property
    def num_xx_merge_stabilizers(self) -> int:
        return len(self._xx_merge_stabilizers)

    @property
    def total_qubits(self) -> int:
        """Total qubit positions: both patches + ZZ merge ancs + XX merge ancs."""
        d = self._distance
        # 2 patches: 2*(2d²-1) = 4d²-2
        # ZZ merge ancillas: d-1
        # XX merge ancillas: d-1
        # (Routing data qubits removed — they were never used in
        #  merge stabiliser circuits or parity computation.)
        return (self.control.total_qubits
                + self.target.total_qubits
                + (d - 1)    # ZZ merge ancillas
                + (d - 1))   # XX merge ancillas

    # ── ZZ merge properties ────────────────────────────────────────────

    @property
    def zz_merge_stabilizers(self) -> List[Stabilizer]:
        """The ZZ merge-boundary stabilisers (weight-2, Z-type)."""
        return list(self._zz_merge_stabilizers)

    @property
    def deactivated_control_z(self) -> List[Stabilizer]:
        """Control patch right Z-boundary stabs deactivated during ZZ merge."""
        return list(self._deactivated_control_z)

    @property
    def deactivated_target_z(self) -> List[Stabilizer]:
        """Target patch left Z-boundary stabs deactivated during ZZ merge."""
        return list(self._deactivated_target_z)

    # ── XX merge properties ────────────────────────────────────────────

    @property
    def xx_merge_stabilizers(self) -> List[Stabilizer]:
        """The XX merge-boundary stabilisers (weight-2, X-type)."""
        return list(self._xx_merge_stabilizers)

    @property
    def deactivated_control_x(self) -> List[Stabilizer]:
        """Control patch bottom X-boundary stabs deactivated during XX merge."""
        return list(self._deactivated_control_x)

    @property
    def deactivated_target_x(self) -> List[Stabilizer]:
        """Target patch bottom X-boundary stabs deactivated during XX merge."""
        return list(self._deactivated_target_x)

    # ── Index translation ──────────────────────────────────────────────

    def global_index(self, patch: str, local_idx: int) -> int:
        """Translate a local patch qubit index to the global index space.

        Parameters
        ----------
        patch : str
            ``"control"`` or ``"target"``.
        local_idx : int
            Qubit index within the patch's local ``SurfaceCodeLayout``.
        """
        if patch == "control":
            return local_idx
        elif patch == "target":
            return local_idx + self._target_offset
        raise ValueError(f"patch must be 'control' or 'target', got {patch!r}")

    def global_data_index(self, patch: str, local_data_idx: int) -> int:
        """Translate a local data qubit index (0..d²-1) to global."""
        return self.global_index(patch, local_data_idx)

    # ── Active stabiliser sets: ZZ merge phase ─────────────────────────

    def active_control_x_during_zz(self) -> List[Stabilizer]:
        """Control patch X-stabilisers active during ZZ merge (all of them).

        X-boundaries are unaffected by the ZZ merge.
        """
        return self.control.x_stabilizers

    def active_control_z_during_zz(self) -> List[Stabilizer]:
        """Control patch Z-stabilisers active during ZZ merge
        (excluding right-boundary Z-stabs)."""
        deact_names = {s.name for s in self._deactivated_control_z}
        return [s for s in self.control.z_stabilizers
                if s.name not in deact_names]

    def active_target_x_during_zz(self) -> List[Stabilizer]:
        """Target patch X-stabilisers active during ZZ merge (all of them).

        X-boundaries are unaffected by the ZZ merge.
        """
        return self.target.x_stabilizers

    def active_target_z_during_zz(self) -> List[Stabilizer]:
        """Target patch Z-stabilisers active during ZZ merge
        (excluding left-boundary Z-stabs)."""
        deact_names = {s.name for s in self._deactivated_target_z}
        return [s for s in self.target.z_stabilizers
                if s.name not in deact_names]

    # ── Active stabiliser sets: XX merge phase ─────────────────────────

    def active_control_x_during_xx(self) -> List[Stabilizer]:
        """Control patch X-stabilisers active during XX merge
        (excluding bottom-boundary X-stabs)."""
        deact_names = {s.name for s in self._deactivated_control_x}
        return [s for s in self.control.x_stabilizers
                if s.name not in deact_names]

    def active_control_z_during_xx(self) -> List[Stabilizer]:
        """Control patch Z-stabilisers active during XX merge (all of them).

        Z-boundaries are unaffected by the XX merge.
        """
        return self.control.z_stabilizers

    def active_target_x_during_xx(self) -> List[Stabilizer]:
        """Target patch X-stabilisers active during XX merge
        (excluding bottom-boundary X-stabs)."""
        deact_names = {s.name for s in self._deactivated_target_x}
        return [s for s in self.target.x_stabilizers
                if s.name not in deact_names]

    def active_target_z_during_xx(self) -> List[Stabilizer]:
        """Target patch Z-stabilisers active during XX merge (all of them).

        Z-boundaries are unaffected by the XX merge.
        """
        return self.target.z_stabilizers

    # ── Build ZZ merge stabilisers ─────────────────────────────────────

    def _build_zz_merge(self) -> None:
        """Build ZZ merge stabilisers along Z-boundaries (rough edges).

        For ZZ merge (rough-to-rough, side-by-side):
        - Control's right Z-boundary stabilisers are deactivated
        - Target's left Z-boundary stabilisers are deactivated
        - d-1 weight-2 ZZ merge stabilisers connect control right-column
          data qubits to target left-column data qubits at matching rows

        The merge stabilisers measure Z_L ⊗ Z_L by creating a chain
        of Z-type parity checks connecting boundary data qubits directly.
        """
        d = self._distance

        # ── Identify boundary data qubits ──
        # Control right column: indices d-1, 2d-1, ..., d²-1
        ctrl_right_col = [row * d + (d - 1) for row in range(d)]
        # Target left column: indices 0, d, 2d, ..., (d-1)*d
        tgt_left_col = [row * d for row in range(d)]

        # ── Identify deactivated boundary stabilisers ──
        ctrl_right_set = set(ctrl_right_col)
        for stab in self.control.z_stabilizers:
            if stab.weight == 2 and all(dq in ctrl_right_set
                                        for dq in stab.data_qubits):
                self._deactivated_control_z.append(stab)

        tgt_left_set = set(tgt_left_col)
        for stab in self.target.z_stabilizers:
            if stab.weight == 2 and all(dq in tgt_left_set
                                        for dq in stab.data_qubits):
                self._deactivated_target_z.append(stab)

        # ── Build ZZ merge stabilisers ──
        # d-1 weight-2 ZZ parity checks.  Each connects one data qubit
        # from the control right column with one from the target left
        # column at the SAME row.
        zz_anc_start = self.zz_merge_ancilla_start
        for i in range(d - 1):
            ctrl_dq = ctrl_right_col[i]      # local index in control, row i
            tgt_dq = tgt_left_col[i]         # local index in target, row i

            # Global indices
            ctrl_global = self.global_index("control", ctrl_dq)
            tgt_global = self.global_index("target", tgt_dq)
            anc_global = zz_anc_start + i

            self._zz_merge_stabilizers.append(Stabilizer(
                name=f"MZ_{i}",
                stab_type="Z",
                ancilla_index=anc_global,
                data_qubits=(ctrl_global, tgt_global),
                coord=(2 * (d - 1) + 1, 2 * i + 1),
            ))

    # ── Build XX merge stabilisers ─────────────────────────────────────

    def _build_xx_merge(self) -> None:
        """Build XX merge stabilisers along X-boundaries (smooth edges).

        For XX merge:
        - Control's bottom X-boundary stabilisers are deactivated
        - Target's bottom X-boundary stabilisers are deactivated
        - d-1 weight-2 XX merge stabilisers are X-type checks

        Each XX merge stabiliser connects one control bottom-row data
        qubit to one target bottom-row data qubit at the same column
        position, measuring X_ctrl ⊗ X_tgt.
        """
        d = self._distance

        # ── Identify boundary data qubits ──
        # Control bottom row: indices (d-1)*d, (d-1)*d+1, ..., d²-1
        ctrl_bottom_row = [(d - 1) * d + col for col in range(d)]
        # Target bottom row: indices (d-1)*d, (d-1)*d+1, ..., d²-1
        tgt_bottom_row = [(d - 1) * d + col for col in range(d)]

        # ── Identify deactivated X-boundary stabilisers ──
        # Control's bottom X-boundary stabs: weight-2 X-stabs whose
        # data qubits are both in the bottom row
        ctrl_bottom_set = set(ctrl_bottom_row)
        for stab in self.control.x_stabilizers:
            if stab.weight == 2 and all(dq in ctrl_bottom_set
                                        for dq in stab.data_qubits):
                self._deactivated_control_x.append(stab)

        # Target's bottom X-boundary stabs
        tgt_bottom_set = set(tgt_bottom_row)
        for stab in self.target.x_stabilizers:
            if stab.weight == 2 and all(dq in tgt_bottom_set
                                        for dq in stab.data_qubits):
                self._deactivated_target_x.append(stab)

        # ── Build XX merge stabilisers ──
        # d-1 weight-2 XX parity checks.  Each connects one data qubit
        # from the control bottom row with one from the target bottom
        # row at the same column.
        xx_anc_start = self.xx_merge_ancilla_start
        for i in range(d - 1):
            ctrl_dq = ctrl_bottom_row[i]     # local index in control, col i
            tgt_dq = tgt_bottom_row[i]       # local index in target, col i

            # Global indices
            ctrl_global = self.global_index("control", ctrl_dq)
            tgt_global = self.global_index("target", tgt_dq)
            anc_global = xx_anc_start + i

            self._xx_merge_stabilizers.append(Stabilizer(
                name=f"MX_{i}",
                stab_type="X",
                ancilla_index=anc_global,
                data_qubits=(ctrl_global, tgt_global),
                coord=(2 * i + 1, 2 * (d - 1) + 1),
            ))

    # ── Pretty printing ────────────────────────────────────────────────

    def print_layout(self) -> None:
        """Print the full lattice surgery layout."""
        d = self._distance
        print(f"Lattice Surgery Layout (d={d}, Sequential ZZ+XX CNOT)")
        print("=" * 70)
        print(f"Total qubits: {self.total_qubits}")
        print(f"  Control patch: 0..{self.control.total_qubits - 1} "
              f"({self.control.total_qubits} qubits)")
        print(f"  Target patch:  {self._target_offset}.."
              f"{self._target_offset + self.target.total_qubits - 1} "
              f"({self.target.total_qubits} qubits)")
        print(f"  ZZ merge ancillas: {self.zz_merge_ancilla_start}.."
              f"{self.zz_merge_ancilla_start + self.num_zz_merge_stabilizers - 1} "
              f"({self.num_zz_merge_stabilizers} qubits)")
        print(f"  XX merge ancillas: {self.xx_merge_ancilla_start}.."
              f"{self.xx_merge_ancilla_start + self.num_xx_merge_stabilizers - 1} "
              f"({self.num_xx_merge_stabilizers} qubits)")
        print()

        print("Deactivated during ZZ merge:")
        for s in self._deactivated_control_z:
            print(f"  Control {s.name} (Z, weight-{s.weight}): "
                  f"data={s.data_qubits}")
        for s in self._deactivated_target_z:
            print(f"  Target  {s.name} (Z, weight-{s.weight}): "
                  f"data={s.data_qubits}")
        print()

        print("ZZ merge stabilisers:")
        for s in self._zz_merge_stabilizers:
            print(f"  {s.name}: ZZ on global qubits {s.data_qubits} "
                  f"(ancilla={s.ancilla_index})")
        print()

        print("Deactivated during XX merge:")
        for s in self._deactivated_control_x:
            print(f"  Control {s.name} (X, weight-{s.weight}): "
                  f"data={s.data_qubits}")
        for s in self._deactivated_target_x:
            print(f"  Target  {s.name} (X, weight-{s.weight}): "
                  f"data={s.data_qubits}")
        print()

        print("XX merge stabilisers:")
        for s in self._xx_merge_stabilizers:
            print(f"  {s.name}: XX on global qubits {s.data_qubits} "
                  f"(ancilla={s.ancilla_index})")
