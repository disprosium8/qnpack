#!/usr/bin/env python3
"""Regression test: EPR-factory pool storage must respect real hardware.

The topology is authoritative for how many communication qubits a QPU has.
Pool storage is allocated from that same pool of qubits, so an over-large
``comm_qubits_reserved`` must be clamped rather than silently addressing
memory positions the hardware does not declare.

Three scenarios:
  1. normal   — reservation fits; expect no warnings, full depth
  2. oversize — comm_qubits_reserved far exceeds capacity; expect a clamp
                warning and allocation bounded by real hardware
  3. tiny HW  — topology patched down to 2 comm qubits per QPU; expect
                allocation to respect that, never addressing position >= 2

Runnable from anywhere; the config lives in ``qnpack/dqc``.
"""
import logging
import os
import sys
import threading
from unittest.mock import patch

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
# parameters.yml and the topology are resolved relative to the cwd.
os.chdir(
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)), '..', 'qnpack', 'dqc'
    )
)

CASE = "grover_4_3qpu"


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.warnings = []

    def emit(self, record):
        if record.levelno >= logging.WARNING:
            msg = record.getMessage()
            if "EPR factory" in msg or "EPR pool" in msg:
                self.warnings.append(msg)


def _watchdog(sec=900):
    def boom():
        print("@@ WATCHDOG", flush=True)
        os._exit(2)
    t = threading.Timer(sec, boom)
    t.daemon = True
    t.start()


def main():
    _watchdog()

    import netsquid as ns
    from qnpack.dqc.config import resolve_measure_qubits
    from qnpack.dqc.frontends import load_frontend
    from qnpack.dqc.protocols.controller import ControllerProtocol
    from qnpack.dqc.sim import DQCSimulation
    from tests.grover_support import GROVER_COLUMNS

    def run(label, reserved, pool, shrink_to=None):
        ns.sim_reset()
        sim = DQCSimulation()
        sim.cfg.entanglement.method = "bsm"
        sim.cfg.epr_factory.enabled = True
        sim.cfg.epr_factory.pool_size_per_pair = pool
        sim.cfg.epr_factory.comm_qubits_reserved = reserved
        sim.cfg.epr_factory.min_fidelity = 0.9
        sim.cfg.sim.iterations = 1
        sim.cfg.circuit.mode = "tket"
        sim.cfg.circuit.dist_commands_file = f"commands/{CASE}.txt"
        sim.cfg.circuit.measure_qubits = "{1: [21, 20], 2: [20], 3: [20]}"
        frontend, source = load_frontend(sim.cfg.circuit, base_dir=sim.base_dir)
        print(f"@@ {label}: mode={sim.cfg.circuit.mode} source={source}", flush=True)
        topology = sim.load_topology()
        if shrink_to is not None:
            # Reclassify the other slots to preserve contiguous IDs and the
            # circuit's data indices starting at position 20.
            for node in topology[0]["nodes"]:
                for qubit in node.get("qubitSettings", {}).get("qubits", []):
                    if qubit["type"] == "communication" and int(qubit["ID"]) > shrink_to:
                        qubit["type"] = "data"

        observations = []
        original = ControllerProtocol._align_pools_with_circuit

        def align(controller):
            original(controller)
            slots = {
                (qid, peer): tuple(config["comm_positions"])
                for qid, factory in controller.factory_by_qpu.items()
                for peer, config in factory.peer_configs.items()
            }
            observations.append((controller._topology_comm_capacity(),
                                 controller._all_circuit_comm_positions(), slots))

        # Spawned workers cannot populate this process's observations or logs.
        cap = _Capture()
        clog = logging.getLogger("qnpack.dqc.protocols.controller")
        clog.addHandler(cap)
        try:
            with patch.object(ControllerProtocol, "_align_pools_with_circuit", align):
                row, columns, *_ = sim._run_one(
                    0, resolve_measure_qubits(sim.cfg.circuit), frontend, topology
                )
        finally:
            clog.removeHandler(cap)

        (capacity, used, slots), = observations
        print(f"@@ {label}: capacity={capacity} circuit={used}", flush=True)
        print(f"@@ {label}: layout={slots} bitstring={row['bitstring']}", flush=True)
        for warning in cap.warnings:
            print(f"@@ {label}: WARN {warning}", flush=True)

        # Grover uses the 1–2 and 1–3 links. QPU 1 splits its budget
        # between both. With two communication slots it has no spare
        # endpoint, so both links must drop their pools on both sides.
        width = 20 if shrink_to is None else shrink_to
        assert capacity == {1: width, 2: width, 3: width}, capacity
        assert used == {1: {0, 1}, 2: {0}, 3: {0}}, used
        assert columns == GROVER_COLUMNS["tket", 3]
        assert len(row["bitstring"]) == 4 and set(row["bitstring"]) <= {"0", "1"}
        expected = set() if shrink_to else {(1, 2), (2, 1), (1, 3), (3, 1)}
        assert slots.keys() == expected, slots
        for qid, hw in capacity.items():
            free = set(range(hw)) - used[qid]
            budget = min(reserved, len(free))
            peers = [positions for (local, _), positions in slots.items() if local == qid]
            allocated = [pos for positions in peers for pos in positions]
            assert len(set(allocated)) == len(allocated) <= budget, allocated
            assert set(allocated) <= free, (qid, allocated, free)
            for positions in peers:
                assert len(positions) == min(pool, budget // len(peers)), (qid, positions)
            if reserved > len(free):
                assert any(f"QPU_{qid} " in w and f"Clamping to {budget}." in w
                           for w in cap.warnings), (qid, cap.warnings)
        if label == "normal":
            assert not cap.warnings, cap.warnings

    print("@@ === 1. normal (reserved=16, pool=8) ===", flush=True)
    run("normal", 16, 8)
    print("@@ === 2. oversize (reserved=500, pool=100) ===", flush=True)
    run("oversize", 500, 100)
    print("@@ === 3. tiny hardware (2 comm qubits/QPU) ===", flush=True)
    run("tinyhw", 16, 8, shrink_to=2)

    print("PASS: pool storage is bounded by topology comm-qubit capacity",
          flush=True)


if __name__ == "__main__":
    main()
