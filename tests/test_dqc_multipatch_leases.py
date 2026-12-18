"""V50. Check capacity, exclusivity and safe lease reuse with real STAB programs."""

from dataclasses import replace

import netsquid as ns
import pytest

from qnpack.ft.codes.surface_code import AncillaCorridorLayout, SurfaceCodeLayout, templates
from qnpack.ft.execution import ProgramRequest
from tests.multipatch_support import FT_TOPOLOGY, multipatch


PATCH = SurfaceCodeLayout(3)
WIDTH = PATCH.total_qubits
WORKSPACE = AncillaCorridorLayout(3, gap=0).total_qubits - 2 * WIDTH


def _init(name, binding):
    return ProgramRequest("run", "prepare", name, 1, templates.initialize(WIDTH), binding)


@pytest.mark.parametrize("topology, reserve, capacity, spare", [
    ("topology/topology_v2.json", 0, 1, 3),
    (FT_TOPOLOGY, 0, 5, 15),
    (FT_TOPOLOGY, WORKSPACE, 4, 9),
])
def test_all_resident_patches_execute_and_next_grant_is_atomic(
        multipatch, topology, reserve, capacity, spare):
    net, leases, service = multipatch(topology_file=topology)
    processor = net.nodes["QPU_1"].qmemory
    if reserve:
        leases.acquire(1, "workspace", reserve)
    patches = [leases.acquire(1, f"patch-{i}", WIDTH) for i in range(capacity)]
    with pytest.raises(ValueError, match=f"QPU 1 needs 17 data positions, only {spare} free"):
        leases.acquire(1, "extra", WIDTH)
    # Failure cannot consume a partial footprint, move a patch or borrow a
    # communication slot. Claim every remaining data position to prove it.
    remainder = leases.acquire(1, "extra", spare)
    assert [b.position for b in remainder] == list(range(processor.num_positions - spare,
                                                         processor.num_positions))
    assert ns.sim_time() == 0 and all(pos.is_empty for pos in processor.mem_positions)

    cycle = templates.patch_round(PATCH)
    jobs = []
    for i, patch in enumerate(patches):
        prep = service.submit(_init(f"init-{i}", patch))
        syndrome = service.submit(ProgramRequest("run", "check", f"round-{i}", 1, cycle, patch))
        jobs.append((prep, syndrome))
    ns.sim_run()
    assert ns.sim_time() == capacity * 86_900
    for i, (prep, syndrome) in enumerate(jobs):
        assert prep.result(timeout=0).started_ns == i * 86_900
        assert len(syndrome.result(timeout=0).records) == 8
    used = {b.position for patch in patches for b in patch}
    assert len(used) == capacity * WIDTH
    assert {i for i, pos in enumerate(processor.mem_positions) if not pos.is_empty} == used
    for qid in (2, 3):
        assert all(pos.is_empty for pos in net.nodes[f"QPU_{qid}"].qmemory.mem_positions)


def test_overlap_and_forged_or_partial_bindings_are_rejected_before_mutation(multipatch):
    net, leases, service = multipatch()
    p = leases.acquire(1, "P", WIDTH)
    with pytest.raises(ValueError, match="Existing lease"):
        leases.acquire(1, "P", WIDTH)
    for invalid in (range(36, 53), [37] * WIDTH, [0, *range(37, 53)]):
        with pytest.raises(ValueError, match="distinct, free data"):
            leases.acquire(1, "Q", WIDTH, positions=invalid)
    q = leases.acquire(1, "Q", WIDTH)
    assert [b.position for b in q] == list(range(37, 54))
    with pytest.raises(ValueError, match="partial"):
        leases.release(p[:-1])
    with pytest.raises(ValueError, match="Aliased"):
        _init("duplicate", (p[0], *p[:-1]))
    forged = (replace(p[0], position=q[0].position), *p[1:])
    with pytest.raises(ValueError, match="stale"):
        service.submit(_init("foreign", forged))
    assert ns.sim_time() == 0
    assert all(pos.is_empty for pos in net.nodes["QPU_1"].qmemory.mem_positions)


def test_pending_reset_prevents_reuse_and_new_epoch_requires_initialization(multipatch):
    _, leases, service = multipatch()
    old = leases.acquire(1, "P", WIDTH)
    positions = [b.position for b in old]
    first = service.submit(_init("first", old))
    cleanup = leases.release(old)
    assert cleanup.cancel()  # Still queued. Cancellation must retain the reservation.
    assert all(leases.is_live(b) for b in old)
    cleanup = leases.release(old)
    ns.sim_run(end_time=1_500)
    assert first.result(timeout=0).finished_ns == 1_000 and not cleanup.done()
    with pytest.raises(ValueError, match="retiring"):
        leases.release(old)
    with pytest.raises(ValueError, match="free data"):
        leases.acquire(1, "replacement", WIDTH, positions=positions)
    # Even a request admitted before cleanup must recheck the lease at dispatch.
    queued = service.submit(_init("queued", old))
    ns.sim_run()
    assert cleanup.result(timeout=0).finished_ns == ns.sim_time() == 2_000
    with pytest.raises(ValueError, match="stale"):
        queued.result(timeout=0)
    new = leases.acquire(1, "P", WIDTH)
    assert [b.position for b in new] == positions
    assert new[0].epoch > old[0].epoch
    with pytest.raises(ValueError, match="stale"):
        service.submit(_init("stale", old))
    with pytest.raises(ValueError, match="Stale"):
        leases.release(old)
    premature = ProgramRequest("run", "check", "premature", 1, templates.patch_round(PATCH), new)
    with pytest.raises(ValueError, match="Initialize"):
        service.submit(premature).result(timeout=0)
    assert ns.sim_time() == 2_000
    initialized = service.submit(_init("fresh", new))
    ns.sim_run()
    assert initialized.result(timeout=0).finished_ns == 3_000
