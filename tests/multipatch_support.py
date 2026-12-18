"""Bounded V50 fixture using the DQC inventory, leases and one real STAB service."""

from itertools import count
from pathlib import Path

import netsquid as ns
import pytest

from qnpack.common.config import Config
from qnpack.dqc.hardware import make_stab_processor, open_stab_service
from qnpack.dqc.network import build_network, load_topology
from qnpack.ft.codes.surface_code.templates import initialize
from qnpack.ft.execution import PositionBinding, ProgramRequest


TESTS = Path(__file__).resolve().parent
FT_TOPOLOGY = "topology/topology_ft_100d_20c.json"


class _FixtureLeases:
    """Deterministic local reservations for V50. No placement or workspace scheduling."""

    def __init__(self, net):
        self._free = {
            entry.qpu_id: {i for i, role in enumerate(entry.positions) if role == "data"}
            for entry in net.hardware_inventory.nodes
        }
        self._active = {}
        self._retiring = set()
        self._epoch = 0
        self._reset_ids = count()
        self.service = open_stab_service(net, run_id="run", session_id="multipatch",
                                         is_live=self.is_live)

    def is_live(self, binding):
        return binding in self._active.get((binding.qpu_id, binding.lease_id), ())

    def acquire(self, qpu_id, lease_id, count, *, positions=None):
        key = (qpu_id, lease_id)
        if key in self._active:
            raise ValueError(f"Existing lease {key}")
        if type(count) is not int or count <= 0 or type(qpu_id) is not int or qpu_id not in self._free:
            raise ValueError("Expected a positive footprint on a known QPU")
        free = self._free[qpu_id]
        if count > len(free):
            raise ValueError(f"QPU {qpu_id} needs {count} data positions, only {len(free)} free")
        selected = sorted(free)[:count] if positions is None else tuple(positions)
        if len(selected) != count or len(set(selected)) != count or not free.issuperset(selected):
            raise ValueError("Expected distinct, free data positions")
        epoch = self._epoch + 1
        binding = tuple(PositionBinding(qpu_id, pos, lease_id, epoch) for pos in selected)
        self._epoch = epoch
        self._active[key] = binding
        free.difference_update(selected)
        return binding

    def release(self, binding):
        """Queue cleanup behind prior work. Failed or cancelled resets retain ownership."""
        first = binding[0]
        key = (first.qpu_id, first.lease_id)
        if self._active.get(key) != binding or key in self._retiring:
            raise ValueError("Stale, partial or retiring lease")
        request = ProgramRequest("run", "cleanup", f"reset-{next(self._reset_ids)}", first.qpu_id,
                                 initialize(len(binding)), binding)
        reset = self.service.submit(request)
        self._retiring.add(key)

        def after_reset(done):
            self._retiring.remove(key)
            if not done.cancelled() and done.exception() is None:
                del self._active[key]
                self._free[first.qpu_id].update(b.position for b in binding)

        reset.add_done_callback(after_reset)
        return reset


@pytest.fixture
def multipatch():
    previous = ns.get_qstate_formalism()
    state = ns.get_random_state().get_state()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    ns.set_random_state(seed=731)
    services = []

    def create(*, noisy=False, topology_file=FT_TOPOLOGY):
        cfg = Config(TESTS / "configs/hardware_profiles.yml")
        cfg.topology.file = topology_file
        if not noisy:
            for profile in cfg.hardware.profiles.values():
                profile.memory.update(T1=0, T2=0)
                profile.gates.update(one_q_error=0, two_q_error=0, reset_error=0, measurement_error=0)
        topology = load_topology(cfg.topology.file, TESTS.parent / "qnpack" / "dqc")
        net, *_ = build_network(cfg, topology, processor_factory=make_stab_processor)
        leases = _FixtureLeases(net)
        services.append(leases.service)
        return net, leases, leases.service

    try:
        yield create
    finally:
        try:
            for service in services:
                service.close().result(timeout=0)
        finally:
            ns.sim_reset()
            ns.set_qstate_formalism(previous)
            ns.get_random_state().set_state(state)
