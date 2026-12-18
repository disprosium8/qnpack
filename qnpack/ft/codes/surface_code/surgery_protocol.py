"""
surgery_protocol.py
-------------------
Protocol coordinator for the three-patch (ancilla-corridor) lattice
surgery CNOT.

Tracks per-round stabilizer outcomes across ``zz_merge`` and ``xx_merge``
(:class:`MergeRecord`), extracts joint logical parities ``s_zz`` and
``s_xx`` over the GF(2) parity supports from :class:`AncillaCorridorLayout`,
records the ancilla Z readout ``s_anc``, and computes the Pauli-frame
byproduct corrections in the Z or X basis:

    Z on control iff s_xx == 1
    X on target  iff (s_zz XOR s_anc) == 1
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .surgery import AncillaCorridorLayout

log = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════
# Merge phase record
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class MergeRecord:
    """Per-round syndrome history for one merge phase.

    Parameters
    ----------
    name : str
        ``"zz"`` or ``"xx"``.
    parity_support : list[str]
        Stabilizer names whose product equals the joint logical operator.
    rounds : list[dict[str, int]]
        Raw per-round outcomes for every active stabilizer.
    """
    name: str
    parity_support: List[str]
    rounds: List[Dict[str, int]] = field(default_factory=list)

    def round_parity(self, rnd: Dict[str, int]) -> int:
        """Parity of the support checks within one round."""
        acc = 0
        for key in self.parity_support:
            acc ^= rnd.get(key, 0)
        return acc

    def parity_series(self) -> List[int]:
        return [self.round_parity(r) for r in self.rounds]

    def last_round_parity(self) -> int:
        """Parity of the support checks in the final round of the merge."""
        if not self.rounds:
            return 0
        return self.round_parity(self.rounds[-1])

    def extract_parity(self) -> Tuple[int, int]:
        """Return ``(parity, n_flips)`` across recorded merge rounds.

        Uses the first-round parity as the baseline projection and flips
        it if a strict majority of subsequent rounds disagree.
        """
        series = self.parity_series()
        if not series:
            return 0, 0
        first = series[0]
        later = series[1:]
        flips = sum(1 for v in later if v != first)
        if later and flips > len(later) / 2:
            return first ^ 1, flips
        return first, flips


# ═══════════════════════════════════════════════════════════════════════════
# Protocol coordinator
# ═══════════════════════════════════════════════════════════════════════════

class CorridorCNOT:
    """Coordinates the ancilla-mediated lattice surgery CNOT.

    Phase sequence::

        0. init, prepare inputs, ancilla in |+>
        1. pre-merge QEC            (R rounds, idle phase)
        2. ZZ merge control-ancilla (d rounds)  -> s_zz
        3. ZZ split                              -> gap measurement
        4. XX merge ancilla-target  (d rounds)  -> s_xx
        5. XX split                              -> gap measurement
        6. post-split QEC           (R rounds, idle phase)
        7. measure ancilla out                   -> s_anc
        8. apply byproduct, read control and target

    Parameters
    ----------
    layout : AncillaCorridorLayout
        The corridor layout.
    """

    def __init__(self, layout: AncillaCorridorLayout):
        self._layout = layout
        self._zz = MergeRecord("zz", layout.zz_parity_support())
        self._xx = MergeRecord("xx", layout.xx_parity_support())

        self._zz_gap_outcomes: Dict[str, int] = {}
        self._xx_gap_outcomes: Dict[str, int] = {}

        self._s_zz: Optional[int] = None
        self._s_xx: Optional[int] = None
        self._s_anc: Optional[int] = None

        self._phase = "idle"

        if not self._zz.parity_support:
            raise ValueError(
                "layout reports no seam checks carrying the ZZ merge "
                "parity; the geometry is wrong"
            )
        if not self._xx.parity_support:
            raise ValueError(
                "layout reports no seam checks carrying the XX merge "
                "parity; the geometry is wrong"
            )

    # ── Properties ─────────────────────────────────────────────────────

    @property
    def layout(self) -> AncillaCorridorLayout:
        return self._layout

    @property
    def phase(self) -> str:
        return self._phase

    @property
    def s_zz(self) -> Optional[int]:
        return self._s_zz

    @property
    def s_xx(self) -> Optional[int]:
        return self._s_xx

    @property
    def s_anc(self) -> Optional[int]:
        return self._s_anc

    # ── Merge recording ────────────────────────────────────────────────

    def begin_zz_merge(self) -> None:
        self._phase = "zz_merge"
        self._zz.rounds.clear()

    def record_zz_round(self, outcomes: Dict[str, int]) -> None:
        self._zz.rounds.append(dict(outcomes))

    def end_zz_merge(self) -> int:
        """Finish the ZZ merge and extract its parity."""
        parity, flips = self._zz.extract_parity()
        self._s_zz = parity
        self._phase = "zz_split"
        log.debug("ZZ merge: parity=%d from %d rounds (%d detection events)",
                  parity, len(self._zz.rounds), flips)
        return parity

    def begin_xx_merge(self) -> None:
        self._phase = "xx_merge"
        self._xx.rounds.clear()

    def record_xx_round(self, outcomes: Dict[str, int]) -> None:
        self._xx.rounds.append(dict(outcomes))

    def end_xx_merge(self) -> int:
        """Finish the XX merge and extract its parity."""
        parity, flips = self._xx.extract_parity()
        self._s_xx = parity
        self._phase = "xx_split"
        log.debug("XX merge: parity=%d from %d rounds (%d detection events)",
                  parity, len(self._xx.rounds), flips)
        return parity

    # ── Split ──────────────────────────────────────────────────────────

    def record_split(self, which: str, outcomes: Dict[str, int]) -> None:
        """Record the gap-qubit measurements that perform a split."""
        if which == "zz":
            self._zz_gap_outcomes = dict(outcomes)
        elif which == "xx":
            self._xx_gap_outcomes = dict(outcomes)
        else:
            raise ValueError(f"which must be 'zz' or 'xx', got {which!r}")

    # ── Readout ────────────────────────────────────────────────────────

    def set_ancilla_readout(self, s_anc: int) -> None:
        """Record the ancilla patch's logical Z outcome."""
        self._s_anc = s_anc

    def byproduct(self) -> Tuple[bool, bool]:
        """Return ``(apply_z_to_control, apply_x_to_target)``.

        Raises
        ------
        RuntimeError
            If called before ``s_zz``, ``s_xx``, and ``s_anc`` are recorded.
        """
        missing = [n for n, v in (("s_zz", self._s_zz),
                                  ("s_xx", self._s_xx),
                                  ("s_anc", self._s_anc)) if v is None]
        if missing:
            raise RuntimeError(
                f"byproduct() needs {', '.join(missing)}; the protocol "
                f"has not completed (phase={self._phase!r})"
            )
        return self._layout.byproduct_correction(
            self._s_zz, self._s_xx, self._s_anc,
        )

    def logical_outputs(
        self,
        ctrl_raw: int,
        tgt_raw: int,
        basis: str = "Z",
    ) -> Tuple[int, int]:
        """Apply the Pauli-frame byproduct to raw Z- or X-basis logical readouts.

        Parameters
        ----------
        ctrl_raw, tgt_raw : int
            Logical Z (when ``basis == 'Z'``) or logical X (when
            ``basis == 'X'``) parities measured on the control and target
            patches.
        basis : {'Z', 'X'}
            Measurement basis of ``control`` and ``target`` (default ``'Z'``).

        Returns
        -------
        (ctrl_out, tgt_out) : tuple[int, int]
            Corrected logical outputs in the requested basis.
        """
        if basis not in ("Z", "X"):
            raise ValueError(f"basis must be 'Z' or 'X', got {basis!r}")
        z_on_control, x_on_target = self.byproduct()
        if basis == "Z":
            ctrl_out = ctrl_raw
            tgt_out = tgt_raw ^ int(x_on_target)
        else:
            ctrl_out = ctrl_raw ^ int(z_on_control)
            tgt_out = tgt_raw
        log.debug(
            "CNOT %s-readout: ctrl_raw=%d -> %d, tgt_raw=%d -> %d "
            "(s_zz=%d, s_xx=%d, s_anc=%d)",
            basis,
            ctrl_raw,
            ctrl_out,
            tgt_raw,
            tgt_out,
            self._s_zz,
            self._s_xx,
            self._s_anc,
        )
        return ctrl_out, tgt_out

    def logical_x_outputs(
        self, ctrl_x_raw: int, tgt_x_raw: int
    ) -> Tuple[int, int]:
        """Apply the Pauli-frame byproduct to raw X-basis logical readouts."""
        return self.logical_outputs(ctrl_x_raw, tgt_x_raw, basis="X")

    # ── Diagnostics ────────────────────────────────────────────────────

    def summary(self) -> Dict[str, object]:
        """Return a diagnostic snapshot of the protocol run."""
        return {
            "phase": self._phase,
            "s_zz": self._s_zz,
            "s_xx": self._s_xx,
            "s_anc": self._s_anc,
            "zz_rounds": len(self._zz.rounds),
            "xx_rounds": len(self._xx.rounds),
            "zz_parity_series": self._zz.parity_series(),
            "xx_parity_series": self._xx.parity_series(),
            "zz_support": list(self._zz.parity_support),
            "xx_support": list(self._xx.parity_support),
        }
