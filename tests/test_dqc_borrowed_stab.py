"""V42. Local d=3 execution on DQC-owned processors, including detach and reuse."""

from concurrent.futures import CancelledError
from pathlib import Path

import netsquid as ns
from netsquid.protocols import Protocol
import pytest

from qnpack.common.config import Config
from qnpack.dqc.hardware import make_stab_processor, open_stab_service
from qnpack.dqc.network import build_network, load_topology
from qnpack.ft.codes.surface_code import SurfaceCodeLayout
from qnpack.ft.codes.surface_code.templates import initialize, patch_round
from qnpack.ft.execution import PositionBinding, ProgramRequest


TEST_DIR = Path(__file__).resolve().parent
DQC_DIR = TEST_DIR.parent / "qnpack" / "dqc"
PATCH = SurfaceCodeLayout(3)
CONTIGUOUS = tuple(range(20, 37))
SCATTERED = (*range(38, 19, -2), *range(21, 34, 2))


@pytest.fixture(autouse=True)
def stab():
    formalism = ns.get_qstate_formalism()
    rng = ns.get_random_state().get_state()
    ns.sim_reset()
    ns.set_qstate_formalism(ns.QFormalism.STAB)
    ns.set_random_state(seed=731)
    yield
    ns.sim_reset()
    ns.set_qstate_formalism(formalism)
    ns.get_random_state().set_state(rng)


def _network(*, swap_roles=False):
    cfg = Config(TEST_DIR / "configs/hardware_profiles.yml")
    for profile in cfg.hardware.profiles.values():
        profile.memory.update(T1=0, T2=0)
        profile.gates.update(one_q_error=0, two_q_error=0, reset_error=0, measurement_error=0)
    topology = load_topology(cfg.topology.file, DQC_DIR)
    if swap_roles:
        node = next(n for n in topology[0]["nodes"] if n["id"] == "LBNL-A")
        slots = {int(q["ID"]) - 1: q for q in node["qubitSettings"]["qubits"]}
        slots[0]["type"], slots[38]["type"] = "data", "communication"
    net, nodes, *_ = build_network(cfg, topology, processor_factory=make_stab_processor)
    return net, nodes[0].qmemory


def _binding(positions, epoch=1):
    return tuple(PositionBinding(1, i, "patch", epoch) for i in positions)


def _open(net, session, binding):
    return open_stab_service(net, run_id="run", session_id=session, is_live=binding.__contains__)


def _request(program_id, template, binding):
    return ProgramRequest("run", "patch", program_id, 1, template, binding)


def _assert_spectator(net, processor, spectator):
    assert net.nodes["QPU_1"].qmemory is processor
    assert processor.peek(39, skip_noise=True)[0] is spectator
    assert ns.qubits.fidelity(spectator, ns.s1, squared=True) == pytest.approx(1)
    assert all(pos.is_empty for pos in processor.mem_positions[:20])


@pytest.mark.parametrize("positions", [CONTIGUOUS, SCATTERED], ids=["contiguous", "scattered"])
@pytest.mark.parametrize("outcome", ["success", "cancel", "failed_submission"])
def test_borrowed_session_preserves_spectator_and_can_rebind(positions, outcome):
    net, processor = _network()
    spectator, = ns.qubits.create_qubits(1)
    ns.qubits.operate(spectator, ns.X)
    processor.put(spectator, positions=[39])
    binding = _binding(positions)
    service = _open(net, "first", binding)
    cycle = patch_round(PATCH)
    init = initialize(PATCH.total_qubits)
    if outcome == "failed_submission":
        # No initialization under this lease. Admission must not mutate memory.
        with pytest.raises(ValueError, match="Initialize"):
            service.submit(_request("round", cycle, binding)).result(timeout=0)
        assert all(processor.mem_positions[i].is_empty for i in positions)
        assert ns.sim_time() == 0
    else:
        first = service.submit(_request("init", init, binding))
        pending = service.submit(_request("round", cycle, binding))
        assert processor.busy
        if outcome == "cancel":
            ns.sim_run(duration=2_000)
            service.cancel("round", "stop")
            assert not service.close().done()
        ns.sim_run()
        assert first.result(timeout=0).finished_ns == 1_000
        if outcome == "cancel":
            with pytest.raises(CancelledError):
                pending.result(timeout=0)
        else:
            result = pending.result(timeout=0)
            assert result.finished_ns == 86_900
            assert len(result.records) == 8
            assert set(result.touched) == set(binding)
        assert ns.sim_time() == 86_900
        assert all(not processor.mem_positions[i].is_empty for i in positions)

    _assert_spectator(net, processor, spectator)
    before = ns.sim_time()
    service.close().result(timeout=0)
    assert ns.sim_time() == before
    _assert_spectator(net, processor, spectator)

    # Same processor and program IDs, new session and lease epoch, no global reset.
    rebound = _binding(positions, epoch=2)
    second = _open(net, "second", rebound)
    try:
        with pytest.raises(ValueError, match="stale"):
            second.submit(_request("init", init, binding))
        second.submit(_request("init", init, rebound))
        pending = second.submit(_request("round", cycle, rebound))
        ns.sim_run()
        result = pending.result(timeout=0)
        assert result.finished_ns == ns.sim_time() == before + 86_900
        assert len(result.records) == 8
        assert all(r.measurement_id.startswith("run/second/") for r in result.records)
    finally:
        second.close().result(timeout=0)
    _assert_spectator(net, processor, spectator)


def test_detach_leaves_independent_timer_to_the_runner():
    fired = []

    class Timer(Protocol):
        def run(self):
            yield self.await_timer(90_000)
            fired.append(ns.sim_time())

    net, _ = _network()
    timer = Timer()
    timer.start()
    binding = _binding(SCATTERED)
    service = _open(net, "timer", binding)
    service.submit(_request("init", initialize(PATCH.total_qubits), binding))
    pending = service.submit(_request("round", patch_round(PATCH), binding))
    # NetSquid excludes callbacks at the end time, so stop one ns after the round.
    ns.sim_run(end_time=86_901)
    assert pending.result(timeout=0).finished_ns == 86_900
    service.close().result(timeout=0)
    assert ns.sim_time() == 86_901 and not fired
    ns.sim_run()
    assert fired == [90_000]


def test_inventory_roles_override_legacy_position_ranges():
    net, processor = _network(swap_roles=True)
    data, communication = _binding([0, 38])
    service = _open(net, "roles", (data, communication))
    try:
        with pytest.raises(ValueError):
            service.submit(_request("forbidden", initialize(1), (communication,)))
        assert processor.mem_positions[38].is_empty and not processor.busy
        allowed = service.submit(_request("allowed", initialize(1), (data,)))
        ns.sim_run()
        assert allowed.result(timeout=0).finished_ns == 1_000
        assert not processor.mem_positions[0].is_empty and processor.mem_positions[38].is_empty
    finally:
        service.close().result(timeout=0)
