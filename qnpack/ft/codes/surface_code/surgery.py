"""
surgery.py
----------
Surface-code lattice geometry for the ancilla-corridor CNOT protocol.

Provides two building blocks:

* :class:`RectangularSurfaceCode` — a rotated surface code on a general
  ``R × C`` data-qubit grid with configurable checkerboard parity so
  sub-patches embedded in a global grid share a single consistent face
  colouring.  When ``R == C == d`` and ``parity == 0`` it is identical
  to a standard distance-``d`` rotated surface code; when ``R == 2d``
  or ``C == 2d`` it describes the joint code of two merged patches.

* :class:`AncillaCorridorLayout` — three ``d × d`` patches (``control``,
  ``ancilla``, ``target``) arranged in an L-shape around a single shared
  ancilla patch so that a CNOT can be performed by two sequential
  merges (smooth ZZ merge ``control ↔ ancilla``, then rough XX merge
  ``ancilla ↔ target``) followed by an ancilla Z-basis split readout.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

from .geometry import Stabilizer


# ═══════════════════════════════════════════════════════════════════════════
# Rectangular rotated surface code with global checkerboard parity
# ═══════════════════════════════════════════════════════════════════════════

class RectangularSurfaceCode:
    """Rotated surface code on an ``R × C`` grid of data qubits.

    Data qubit at row ``r ∈ [0, R)`` and column ``c ∈ [0, C)`` has index
    ``r * C + c``.  The stabilizer placement generalizes the standard
    rotated-box construction with an optional checkerboard offset
    ``parity ∈ {0, 1}`` (`parity = (row0 + col0) % 2` when embedded at
    global grid origin ``(row0, col0)``):

    * Weight-4 interior faces at ``(fr, fc)`` for ``0 <= fr < R-1`` and
      ``0 <= fc < C-1``, typed by ``(fr + fc + parity) % 2`` (even → X,
      odd → Z).
    * Weight-2 X-type boundary arches along the top (``fr = -1``) where
      ``(fc - 1 + parity) % 2 == 0`` and along the bottom (``fr = R-1``)
      where ``(fc + R - 1 + parity) % 2 == 0``.
    * Weight-2 Z-type boundary arches along the left (``fc = -1``) where
      ``(fr - 1 + parity) % 2 == 1`` and along the right (``fc = C-1``)
      where ``(fr + C - 1 + parity) % 2 == 1``.

    Logical operators:

    * ``logical_z_support`` — top row ``[(0, c) for c in range(C)]``
    * ``logical_x_support`` — left column ``[(r, 0) for r in range(R)]``
    """

    def __init__(self, rows: int, cols: int, parity: int = 0) -> None:
        if rows < 2 or cols < 2:
            raise ValueError(
                f"rows and cols must be integers >= 2, got ({rows}, {cols})"
            )
        self.rows = rows
        self.cols = cols
        self.parity = parity % 2
        self._x_stabilizers: List[Stabilizer] = []
        self._z_stabilizers: List[Stabilizer] = []
        self._build()

    @property
    def num_data_qubits(self) -> int:
        return self.rows * self.cols

    @property
    def num_ancillas(self) -> int:
        return len(self._x_stabilizers) + len(self._z_stabilizers)

    @property
    def total_qubits(self) -> int:
        return self.num_data_qubits + self.num_ancillas

    @property
    def x_stabilizers(self) -> List[Stabilizer]:
        return list(self._x_stabilizers)

    @property
    def z_stabilizers(self) -> List[Stabilizer]:
        return list(self._z_stabilizers)

    @property
    def all_stabilizers(self) -> List[Stabilizer]:
        return self._x_stabilizers + self._z_stabilizers

    @property
    def logical_z_support(self) -> Tuple[int, ...]:
        return tuple(range(self.cols))

    @property
    def logical_x_support(self) -> Tuple[int, ...]:
        return tuple(r * self.cols for r in range(self.rows))

    def q(self, r: int, c: int) -> int:
        return r * self.cols + c

    def rc(self, q: int) -> Tuple[int, int]:
        return divmod(q, self.cols)

    def _build(self) -> None:
        R, C = self.rows, self.cols
        p = self.parity
        x_raw: List[Tuple[Tuple[int, int], Tuple[int, ...]]] = []
        z_raw: List[Tuple[Tuple[int, int], Tuple[int, ...]]] = []

        # Interior weight-4 faces:
        #   X-type uses Z-order (NW, NE, SW, SE) -> horizontal X hooks (perp X_L)
        #   Z-type uses N-order (NW, SW, NE, SE) -> vertical Z hooks (perp Z_L)
        for fr in range(R - 1):
            for fc in range(C - 1):
                nw = self.q(fr, fc)
                ne = self.q(fr, fc + 1)
                sw = self.q(fr + 1, fc)
                se = self.q(fr + 1, fc + 1)
                coord = (2 * fc + 1, 2 * fr + 1)
                if (fr + fc + p) % 2 == 0:
                    x_raw.append((coord, (nw, ne, sw, se)))
                else:
                    z_raw.append((coord, (nw, sw, ne, se)))

        # Top boundary (virtual face row fr = -1): X-arches
        for fc in range(C - 1):
            if (fc - 1 + p) % 2 == 0:
                coord = (2 * fc + 1, 0)
                x_raw.append((coord, (self.q(0, fc), self.q(0, fc + 1))))

        # Bottom boundary (virtual face row fr = R - 1): X-arches
        for fc in range(C - 1):
            if (fc + R - 1 + p) % 2 == 0:
                coord = (2 * fc + 1, 2 * (R - 1))
                x_raw.append(
                    (coord, (self.q(R - 1, fc), self.q(R - 1, fc + 1)))
                )

        # Left boundary (virtual face col fc = -1): Z-arches
        for fr in range(R - 1):
            if (fr - 1 + p) % 2 == 1:
                coord = (0, 2 * fr + 1)
                z_raw.append((coord, (self.q(fr, 0), self.q(fr + 1, 0))))

        # Right boundary (virtual face col fc = C - 1): Z-arches
        for fr in range(R - 1):
            if (fr + C - 1 + p) % 2 == 1:
                coord = (2 * (C - 1), 2 * fr + 1)
                z_raw.append(
                    (coord, (self.q(fr, C - 1), self.q(fr + 1, C - 1)))
                )

        x_raw.sort(key=lambda item: (item[0][1], item[0][0]))
        z_raw.sort(key=lambda item: (item[0][1], item[0][0]))

        anc_base = self.num_data_qubits
        for i, (coord, dq) in enumerate(x_raw):
            self._x_stabilizers.append(
                Stabilizer(f"X_{i}", "X", anc_base + i, dq, coord)
            )
        z_base = anc_base + len(x_raw)
        for i, (coord, dq) in enumerate(z_raw):
            self._z_stabilizers.append(
                Stabilizer(f"Z_{i}", "Z", z_base + i, dq, coord)
            )


# ═══════════════════════════════════════════════════════════════════════════
# Ancilla-corridor layout (control + ancilla + target in an L)
# ═══════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class PatchPlacement:
    """Embedding of a ``d × d`` patch in the global grid."""
    name: str
    row0: int
    col0: int
    distance: int


class AncillaCorridorLayout:
    """Three ``d × d`` patches arranged around a shared ancilla patch::

             cols: 0 .. d-1       d+g .. 2d+g-1
        rows 0..d-1:      [ CONTROL ]
                          (ZZ seam)
        rows d+g..2d+g-1: [ ANCILLA ] (XX) [ TARGET ]

    * ``gap = 0`` (default): patches sit directly adjacent on the global
      grid.  During a merge the two patches form a ``2d × d`` (ZZ) or
      ``d × 2d`` (XX) :class:`RectangularSurfaceCode` sharing the global
      checkerboard colouring ``(gr + gc) % 2``.  Opposite-type weight-2
      boundary arches along the seam fuse into weight-4 checks, while
      ``(d+1)/2`` new seam checks of the merge type measure the joint
      logical parity.
    * ``gap > 0``: inserts ``g`` rows/columns of gap data qubits between
      patches.

    Stabilizer identity
    -------------------
    Stabilizers across ``idle``, ``zz_merge``, and ``xx_merge`` are keyed
    by ``(stab_type, data_qubits)``.  Single-patch stabilizers retain
    their canonical name and ancilla index (``c_X_0``, ``a_Z_1``,
    ``t_X_2``, ...) across phases; merged seam checks and fused weight-4
    seam checks receive ``ZZM_...`` or ``XXM_...`` names and dedicated
    ancilla indices.
    """

    PATCH_NAMES = ("control", "ancilla", "target")
    PATCHES = PATCH_NAMES

    def __init__(self, distance: int, gap: int = 0) -> None:
        if distance < 3 or distance % 2 == 0:
            raise ValueError(f"distance must be odd >= 3, got {distance}")
        if gap < 0 or (gap > 0 and gap % 2 == 0):
            raise ValueError(f"gap must be 0 or odd >= 1, got {gap}")
        self.distance = distance
        self.gap = gap
        d, g = distance, gap

        self.placements: Dict[str, PatchPlacement] = {
            "control": PatchPlacement("control", 0, 0, d),
            "ancilla": PatchPlacement("ancilla", d + g, 0, d),
            "target":  PatchPlacement("target",  d + g, d + g, d),
        }

        # Allocate global data-qubit indices on the active cells of the L
        self._coord_to_q: Dict[Tuple[int, int], int] = {}
        self._q_to_coord: Dict[int, Tuple[int, int]] = {}

        def _alloc_rect(r0: int, c0: int, nr: int, nc: int) -> List[int]:
            out: List[int] = []
            for r in range(r0, r0 + nr):
                for c in range(c0, c0 + nc):
                    if (r, c) not in self._coord_to_q:
                        idx = len(self._coord_to_q)
                        self._coord_to_q[(r, c)] = idx
                        self._q_to_coord[idx] = (r, c)
                    out.append(self._coord_to_q[(r, c)])
            return out

        for pl in self.placements.values():
            _alloc_rect(pl.row0, pl.col0, d, d)
        self.zz_gap_qubits: Tuple[int, ...] = tuple(_alloc_rect(d, 0, g, d))
        self.xx_gap_qubits: Tuple[int, ...] = tuple(_alloc_rect(d + g, d, d, g))

        self.num_data_qubits: int = len(self._coord_to_q)

        # Build canonical single-patch stabilizers with global checkerboard parity
        self._next_ancilla: int = self.num_data_qubits
        self._canonical_by_support: Dict[Tuple[str, Tuple[int, ...]], Stabilizer] = {}
        self._by_name: Dict[str, Stabilizer] = {}

        self._patch_codes: Dict[str, RectangularSurfaceCode] = {}
        self._patch_stabs: Dict[str, List[Stabilizer]] = {}
        for name, pl in self.placements.items():
            parity = (pl.row0 + pl.col0) % 2
            sub = RectangularSurfaceCode(d, d, parity=parity)
            self._patch_codes[name] = sub
            self._patch_stabs[name] = self._remap_code(
                sub, (pl.row0, pl.col0), prefix=name[0], deduplicate=False
            )

        # Merged codes:
        #   ZZ merge = control + zz_gap + ancilla -> (2d + g) x d at (0, 0)
        #   XX merge = ancilla + xx_gap + target  -> d x (2d + g) at (d + g, 0)
        zz_origin = (0, 0)
        xx_origin = (d + g, 0)
        self._zz_code = RectangularSurfaceCode(
            2 * d + g, d, parity=(zz_origin[0] + zz_origin[1]) % 2
        )
        self._xx_code = RectangularSurfaceCode(
            d, 2 * d + g, parity=(xx_origin[0] + xx_origin[1]) % 2
        )
        self._zz_merged = self._remap_code(
            self._zz_code, zz_origin, prefix="ZZM", deduplicate=True
        )
        self._xx_merged = self._remap_code(
            self._xx_code, xx_origin, prefix="XXM", deduplicate=True
        )

        self.total_qubits: int = self._next_ancilla

        # Precompute fused seam triples and GF(2) parity supports
        self._zz_fused_triples = self._compute_fused_triples("zz")
        self._xx_fused_triples = self._compute_fused_triples("xx")
        self._zz_parity_stabs, self._zz_full_parity_stabs = (
            self._compute_zz_parity_support()
        )
        self._xx_parity_stabs, self._xx_full_parity_stabs = (
            self._compute_xx_parity_support()
        )

    def _remap_code(
        self,
        code: RectangularSurfaceCode,
        origin: Tuple[int, int],
        prefix: str,
        deduplicate: bool = True,
    ) -> List[Stabilizer]:
        r0, c0 = origin
        out: List[Stabilizer] = []
        for s in code.all_stabilizers:
            dq = tuple(
                self._coord_to_q[(r0 + code.rc(q)[0], c0 + code.rc(q)[1])]
                for q in s.data_qubits
            )
            key = (s.stab_type, dq)
            if deduplicate and key in self._canonical_by_support:
                out.append(self._canonical_by_support[key])
                continue
            anc = self._next_ancilla
            self._next_ancilla += 1
            global_coord = (s.coord[0] + 2 * c0, s.coord[1] + 2 * r0)
            stab = Stabilizer(
                f"{prefix}_{s.name}", s.stab_type, anc, dq, global_coord
            )
            self._canonical_by_support[key] = stab
            self._by_name[stab.name] = stab
            out.append(stab)
        return out

    # ── Patch queries ──────────────────────────────────────────────────

    def patch_data_qubits(self, patch: str) -> List[int]:
        pl = self.placements[patch]
        return [
            self._coord_to_q[(pl.row0 + r, pl.col0 + c)]
            for r in range(pl.distance)
            for c in range(pl.distance)
        ]

    def patch_data_indices(self, patch: str) -> List[int]:
        """Alias for :meth:`patch_data_qubits`."""
        return self.patch_data_qubits(patch)

    def gap_data_indices(self, which: str) -> List[int]:
        """Return global data-qubit indices in the ``zz`` or ``xx`` gap."""
        if which == "zz":
            return list(self.zz_gap_qubits)
        if which == "xx":
            return list(self.xx_gap_qubits)
        raise ValueError(f"which must be 'zz' or 'xx', got {which!r}")

    def patch_stabilizers(self, patch: str) -> List[Stabilizer]:
        return list(self._patch_stabs[patch])

    def logical_z_support(self, patch: str) -> Tuple[int, ...]:
        """Top row of ``patch`` (commutes with all patch stabilizers)."""
        pl = self.placements[patch]
        return tuple(
            self._coord_to_q[(pl.row0, pl.col0 + c)]
            for c in range(pl.distance)
        )

    def logical_x_support(self, patch: str) -> Tuple[int, ...]:
        """Left column of ``patch`` (commutes with all patch stabilizers)."""
        pl = self.placements[patch]
        return tuple(
            self._coord_to_q[(pl.row0 + r, pl.col0)]
            for r in range(pl.distance)
        )

    def get_stabilizer_by_name(self, name: str) -> Stabilizer:
        return self._by_name[name]

    def coord_of_data_qubit(self, q: int) -> Tuple[int, int]:
        """Return ``(col, row)`` in the global Stim coordinate convention."""
        r, c = self._q_to_coord[q]
        return (2 * c, 2 * r)

    @property
    def data_coords(self) -> Dict[int, Tuple[int, int]]:
        """Map from global data qubit index ``q`` to ``(row, col)`` grid coordinate."""
        return dict(self._q_to_coord)

    @property
    def all_stabilizers(self) -> List[Stabilizer]:
        """All canonical stabilizers across all phases (idle, zz_merge, xx_merge)."""
        return list(self._by_name.values())

    # ── Phase stabilizer sets ──────────────────────────────────────────

    def idle_stabilizers(self) -> List[Stabilizer]:
        """All three patches running independently."""
        return (
            self._patch_stabs["control"]
            + self._patch_stabs["ancilla"]
            + self._patch_stabs["target"]
        )

    def zz_merged_stabilizers(self) -> List[Stabilizer]:
        """Control + ancilla merged along Z; target idling."""
        return self._zz_merged + self._patch_stabs["target"]

    def xx_merged_stabilizers(self) -> List[Stabilizer]:
        """Ancilla + target merged along X; control idling."""
        return self._patch_stabs["control"] + self._xx_merged

    def stabilizers_for_phase(self, phase: str) -> List[Stabilizer]:
        """Return the active stabilizer list for ``phase``."""
        if phase == "idle":
            return self.idle_stabilizers()
        if phase == "zz_merge":
            return self.zz_merged_stabilizers()
        if phase == "xx_merge":
            return self.xx_merged_stabilizers()
        raise ValueError(f"Unknown surgery phase {phase!r}")

    def active_stabilizers(self, phase: str) -> List[Stabilizer]:
        """Alias for :meth:`stabilizers_for_phase`."""
        return self.stabilizers_for_phase(phase)

    def seam_stabilizers(self, which: str) -> List[Stabilizer]:
        """Return the checks in a merged code that are NOT present in the
        two constituent patches when idling (i.e. newly added seam checks
        plus weight-4 checks formed by fusing two weight-2 boundary arches).
        """
        if which == "zz":
            idle_keys = {
                (s.stab_type, s.data_qubits)
                for s in (
                    self._patch_stabs["control"] + self._patch_stabs["ancilla"]
                )
            }
            return [
                s for s in self._zz_merged
                if (s.stab_type, s.data_qubits) not in idle_keys
            ]
        if which == "xx":
            idle_keys = {
                (s.stab_type, s.data_qubits)
                for s in (
                    self._patch_stabs["ancilla"] + self._patch_stabs["target"]
                )
            }
            return [
                s for s in self._xx_merged
                if (s.stab_type, s.data_qubits) not in idle_keys
            ]
        raise ValueError(f"which must be 'zz' or 'xx', got {which!r}")

    def zz_seam_stabilizers(self) -> List[Stabilizer]:
        """Return the ZZ-merge seam stabilizers."""
        return self.seam_stabilizers("zz")

    def xx_seam_stabilizers(self) -> List[Stabilizer]:
        """Return the XX-merge seam stabilizers."""
        return self.seam_stabilizers("xx")

    def fused_seam_triples(
        self, which: str
    ) -> List[Tuple[Stabilizer, Stabilizer, Stabilizer]]:
        """Return ``(fused_stab, arch_a, arch_b)`` triples along seam ``which``.

        During a merge with ``gap == 0``, each pair of opposite-type
        weight-2 boundary arches facing each other across the seam fuses
        into a single weight-4 check ``fused_stab = arch_a * arch_b``.
        Across the ``idle -> merge`` transition, ``m(fused_stab)`` is
        deterministically equal to ``m(arch_a) ^ m(arch_b)``; across the
        ``merge -> split`` transition, ``m(arch_a) ^ m(arch_b)`` is
        deterministically equal to ``m(fused_stab)``.
        """
        if which == "zz":
            return list(self._zz_fused_triples)
        if which == "xx":
            return list(self._xx_fused_triples)
        raise ValueError(f"which must be 'zz' or 'xx', got {which!r}")

    def _compute_fused_triples(
        self, which: str
    ) -> List[Tuple[Stabilizer, Stabilizer, Stabilizer]]:
        if which == "zz":
            stabs_a = self._patch_stabs["control"]
            stabs_b = self._patch_stabs["ancilla"]
        else:
            stabs_a = self._patch_stabs["ancilla"]
            stabs_b = self._patch_stabs["target"]

        seam = self.seam_stabilizers(which)
        triples: List[Tuple[Stabilizer, Stabilizer, Stabilizer]] = []
        for s_m in seam:
            dq_m = set(s_m.data_qubits)
            for s_a in stabs_a:
                if s_a.stab_type != s_m.stab_type:
                    continue
                dq_a = set(s_a.data_qubits)
                if not dq_a.issubset(dq_m):
                    continue
                rem = dq_m - dq_a
                if not rem:
                    continue
                for s_b in stabs_b:
                    if s_b.stab_type == s_m.stab_type and set(s_b.data_qubits) == rem:
                        triples.append((s_m, s_a, s_b))
        return triples

    def seam_connectivity(self, which: str) -> Dict[str, int]:
        """Diagnostic summary of how the seam checks touch the two patches."""
        if which == "zz":
            pa = set(self.patch_data_qubits("control"))
            pb = set(self.patch_data_qubits("ancilla"))
        elif which == "xx":
            pa = set(self.patch_data_qubits("ancilla"))
            pb = set(self.patch_data_qubits("target"))
        else:
            raise ValueError(which)
        seam = self.seam_stabilizers(which)
        both = sum(
            1 for s in seam
            if (set(s.data_qubits) & pa) and (set(s.data_qubits) & pb)
        )
        return {"total_seam_checks": len(seam), "straddling": both}

    # ── Staggered 3–1 XX seam helpers (arXiv:2503.04968v1, Fig. 6) ─────

    def xx_staggered_target_qubits(self) -> Tuple[int, ...]:
        """Return the ``(d - 1) // 2`` odd-row left-boundary data qubits of
        ``target`` placed on the ``QPU_A`` side of the staggered 3–1 seam
        during ``xx_merge`` (Shalby et al., arXiv:2503.04968v1, Fig. 6).
        """
        pl = self.placements["target"]
        return tuple(
            self._coord_to_q[(pl.row0 + r, pl.col0)]
            for r in range(1, pl.distance, 2)
        )

    def xx_qpu_a_data_qubits(self, seam_mode: str = "staggered") -> Set[int]:
        """Return global data-qubit indices on the ``QPU_A`` side of the
        inter-QPU cut during ``xx_merge``.

        * ``"straight"``: ``control + ancilla + zz_gap`` (2–2 vertical cut).
        * ``"staggered"``: adds :meth:`xx_staggered_target_qubits` so every
          cross-QPU stabilizer has a 3–1, 1–3, or 1–1 split with
          ``min(|D_A|, |D_B|) == 1`` (eliminating weight-2 EPR hook errors).
        """
        if seam_mode not in ("staggered", "straight"):
            raise ValueError(
                f"seam_mode must be 'staggered' or 'straight', got {seam_mode!r}"
            )
        qa: Set[int] = (
            set(self.patch_data_qubits("control"))
            | set(self.patch_data_qubits("ancilla"))
            | set(self.zz_gap_qubits)
        )
        if seam_mode == "staggered":
            qa |= set(self.xx_staggered_target_qubits())
        return qa

    def order_staggered_3_1_qubits(
        self, stab_type: str, qubits_side: Tuple[int, ...]
    ) -> Tuple[int, ...]:
        """Order the 3-qubit side ``(q0, q1, q2)`` of a 3–1 or 1–3 split
        weight-4 stabilizer according to the orthogonal ИZ schedule
        (arXiv:2503.04968v1, Fig. 6).

        A mid-cycle local fault between the 1st and 2nd CNOT on the 3-qubit
        side propagates to the *last two* qubits ``(q1, q2)``:

        * For an ``X`` stabilizer, ``(q1, q2)`` are chosen to share a row
          (horizontal pair, perpendicular to vertical ``X_L``).
        * For a ``Z`` stabilizer, ``(q1, q2)`` are chosen to share a column
          (vertical pair, perpendicular to horizontal ``Z_L``).
        """
        if len(qubits_side) != 3:
            return tuple(qubits_side)
        rc_map = {q: self._q_to_coord[q] for q in qubits_side}
        if stab_type == "X":
            by_row: Dict[int, List[int]] = {}
            for q in qubits_side:
                r, _ = rc_map[q]
                by_row.setdefault(r, []).append(q)
            horiz_pair = next(
                (qs for qs in by_row.values() if len(qs) == 2), None
            )
            if horiz_pair is None:
                return tuple(qubits_side)
            horiz_sorted = sorted(horiz_pair, key=lambda q: rc_map[q][1])
            lone = next(q for q in qubits_side if q not in horiz_sorted)
            return (lone, horiz_sorted[0], horiz_sorted[1])
        else:
            by_col: Dict[int, List[int]] = {}
            for q in qubits_side:
                _, c = rc_map[q]
                by_col.setdefault(c, []).append(q)
            vert_pair = next(
                (qs for qs in by_col.values() if len(qs) == 2), None
            )
            if vert_pair is None:
                return tuple(qubits_side)
            vert_sorted = sorted(vert_pair, key=lambda q: rc_map[q][0])
            lone = next(q for q in qubits_side if q not in vert_sorted)
            return (lone, vert_sorted[0], vert_sorted[1])

    def xx_cross_qpu_stabilizer_splits(
        self, seam_mode: str = "staggered"
    ) -> List[Tuple[Stabilizer, Tuple[int, ...], Tuple[int, ...]]]:
        """Return ``(stab, d_a, d_b)`` for every ``xx_merge`` stabilizer
        that spans both ``QPU_A`` and ``QPU_B`` under ``seam_mode``.
        """
        qa = self.xx_qpu_a_data_qubits(seam_mode=seam_mode)
        splits: List[Tuple[Stabilizer, Tuple[int, ...], Tuple[int, ...]]] = []
        for s in self.xx_merged_stabilizers():
            da = tuple(q for q in s.data_qubits if q in qa)
            db = tuple(q for q in s.data_qubits if q not in qa)
            if da and db:
                if seam_mode == "staggered":
                    da = self.order_staggered_3_1_qubits(s.stab_type, da)
                    db = self.order_staggered_3_1_qubits(s.stab_type, db)
                splits.append((s, da, db))
        return splits

    # ── Merge-parity supports ──────────────────────────────────────────

    def zz_parity_support(self) -> List[str]:
        """Names of the ``zz_merge`` Z-stabilizers whose exact product
        equals ``Z_L(control) * Z_L(ancilla)``.
        """
        return list(self._zz_full_parity_stabs)

    def zz_seam_parity_support(self) -> List[str]:
        """Seam-only subset of :meth:`zz_parity_support`."""
        return list(self._zz_parity_stabs)

    def zz_full_parity_support(self) -> List[str]:
        """Alias for :meth:`zz_parity_support`."""
        return list(self._zz_full_parity_stabs)

    def xx_parity_support(self) -> List[str]:
        """Names of the ``xx_merge`` X-stabilizers whose exact product
        equals ``X_L(ancilla) * X_L(target)``.

        Includes the ancilla patch's interior X-stabilizers (in particular
        its top-boundary weight-2 X arches, which are randomized when the
        preceding ``zz_merge`` splits) together with the XX-seam checks.
        """
        return list(self._xx_full_parity_stabs)

    def xx_seam_parity_support(self) -> List[str]:
        """Seam-only subset of :meth:`xx_parity_support`."""
        return list(self._xx_parity_stabs)

    def xx_full_parity_support(self) -> List[str]:
        """Alias for :meth:`xx_parity_support`."""
        return list(self._xx_full_parity_stabs)

    def _compute_zz_parity_support(self) -> Tuple[List[str], List[str]]:
        target = (
            set(self.logical_z_support("control"))
            ^ set(self.logical_z_support("ancilla"))
        )
        z_stabs = [s for s in self._zz_merged if s.stab_type == "Z"]
        sol = self._solve_gf2_support(z_stabs, target)
        seam_names = {s.name for s in self.seam_stabilizers("zz")}
        return (
            [s.name for s in sol if s.name in seam_names],
            [s.name for s in sol],
        )

    def _compute_xx_parity_support(self) -> Tuple[List[str], List[str]]:
        target = (
            set(self.logical_x_support("ancilla"))
            ^ set(self.logical_x_support("target"))
        )
        x_stabs = [s for s in self._xx_merged if s.stab_type == "X"]
        sol = self._solve_gf2_support(x_stabs, target)
        seam_names = {s.name for s in self.seam_stabilizers("xx")}
        return (
            [s.name for s in sol if s.name in seam_names],
            [s.name for s in sol],
        )

    def _solve_gf2_support(
        self, stabs: List[Stabilizer], target_qubits: Set[int]
    ) -> List[Stabilizer]:
        """Find ``S ⊆ stabs`` with ``symmetric_difference(S) == target_qubits``."""
        m = len(stabs)
        n = self.num_data_qubits
        A = np.zeros((n, m + 1), dtype=np.uint8)
        for j, s in enumerate(stabs):
            for q in s.data_qubits:
                A[q, j] ^= 1
        for q in target_qubits:
            A[q, m] = 1
        pivots: List[Tuple[int, int]] = []
        row = 0
        for col in range(m):
            piv = None
            for r in range(row, n):
                if A[r, col]:
                    piv = r
                    break
            if piv is None:
                continue
            A[[row, piv]] = A[[piv, row]]
            for r in range(n):
                if r != row and A[r, col]:
                    A[r] ^= A[row]
            pivots.append((row, col))
            row += 1
        if np.any(A[row:, m]):
            return []
        chosen: List[Stabilizer] = []
        for r, c in pivots:
            if A[r, m]:
                chosen.append(stabs[c])
        return chosen

    # ── Pauli-frame byproduct table ────────────────────────────────────

    @classmethod
    def byproduct_correction(
        cls, s_zz: int, s_xx: int, s_anc: int
    ) -> Tuple[bool, bool]:
        """Return ``(apply_Z_to_control, apply_X_to_target)``.

        For the standard ancilla-corridor CNOT:
        1. Prepare ``ancilla`` in ``|+_L⟩``
        2. Measure ``Z_L(control) * Z_L(ancilla)`` -> outcome ``s_zz ∈ {0, 1}``
        3. Measure ``X_L(ancilla) * X_L(target)``  -> outcome ``s_xx ∈ {0, 1}``
        4. Measure ``Z_L(ancilla)``                -> outcome ``s_anc ∈ {0, 1}``

        Applying ``Z^{s_xx}`` to ``control`` and ``X^{s_zz ^ s_anc}`` to
        ``target`` completes the exact logical ``CNOT(control -> target)``.
        """
        apply_z_ctrl = bool(s_xx & 1)
        apply_x_tgt = bool((s_zz ^ s_anc) & 1)
        return apply_z_ctrl, apply_x_tgt

    # ── Reporting ──────────────────────────────────────────────────────

    def print_layout(self) -> None:
        d, g = self.distance, self.gap
        print(f"AncillaCorridorLayout(d={d}, gap={g})")
        print("=" * 68)
        print(f"Data qubits: {self.num_data_qubits} "
              f"(3 patches of {d * d} + 2 gap regions of {g * d})")
        print(f"Total qubits (incl. syndrome ancillas): {self.total_qubits}")
        print()
        for name, pl in self.placements.items():
            print(f"  {name:<9s} rows {pl.row0}.."
                  f"{pl.row0 + pl.distance - 1}, cols {pl.col0}.."
                  f"{pl.col0 + pl.distance - 1}")
        print()
        print(f"  idle      stabilisers: {len(self.active_stabilizers('idle'))}")
        print(f"  zz_merge  stabilisers: "
              f"{len(self.active_stabilizers('zz_merge'))} "
              f"(seam {len(self.zz_seam_stabilizers())})")
        print(f"  xx_merge  stabilisers: "
              f"{len(self.active_stabilizers('xx_merge'))} "
              f"(seam {len(self.xx_seam_stabilizers())})")
        print()
        print(f"  ZZ parity support: {self.zz_parity_support()}")
        print(f"  XX parity support: {self.xx_parity_support()}")
