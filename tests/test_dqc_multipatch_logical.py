"""V50. Two independent distance-three patches on one timed STAB processor."""

import netsquid as ns
import pytest

from qnpack.ft.codes.surface_code import SurfaceCodeLayout, templates
from qnpack.ft.execution import Instruction, ProgramRequest, ProgramTemplate
from tests.multipatch_support import multipatch


PATCH = SurfaceCodeLayout(3)
WIDTH = PATCH.total_qubits
DATA = range(PATCH.num_data_qubits)
ROUND = templates.patch_round(PATCH)
SUPPORT = {"X": PATCH.logical_x_support, "Z": PATCH.logical_z_support}


def _run(service, binding, name, template):
    """Check record identity even when two patches emit identical local keys."""
    lease = binding[0]
    program_id = f"{lease.lease_id}-{lease.epoch}-{name}"
    pending = service.submit(ProgramRequest(
        "run", lease.lease_id, program_id, 1, template, binding,
    ))
    ns.sim_run()
    result = pending.result(timeout=0)
    assert result.program_id == program_id and result.op_id == lease.lease_id
    assert set(result.touched) == {
        binding[i] for op in template.instructions for i in op.operands
    }
    prefix = f"run/{service.spec.session_id}/{program_id}"
    assert [r.event_id for r in result.records] == [
        f"{prefix}/e/{i}" for i, op in enumerate(template.instructions) if op.output_key
    ]
    assert [r.measurement_id for r in result.records] == [
        f"{prefix}/m/{key}" for key in template.output_keys
    ]
    return result


def _bits(result):
    return {r.measurement_id.rsplit("/", 1)[1]: r.value for r in result.records}


def _project(service, binding, basis):
    _run(service, binding, "init", templates.initialize(WIDTH))
    if basis == "X":
        _run(service, binding, "plus", templates.prepare_plus(WIDTH, DATA))
    first = _bits(_run(service, binding, "first", ROUND))
    assert set(first) == {s.name for s in PATCH.all_stabilizers}
    # Only checks in the preparation basis have deterministic initial signs.
    assert all(first[s.name] == 0 for s in PATCH.all_stabilizers if s.stab_type == basis)
    return first


def _flip(service, binding, basis):
    pauli = "X" if basis == "Z" else "Z"
    _run(service, binding, "flip", templates.logical_pauli(WIDTH, SUPPORT[pauli], pauli))


def _parity(result, basis):
    bits = _bits(result)
    return sum(bits[f"d{i}"] for i in SUPPORT[basis]) % 2


def _read(service, binding, basis):
    return _run(service, binding, "read", templates.measure_data(WIDTH, DATA, basis))


def _check_unused(net, *bindings):
    memory = net.nodes["QPU_1"].qmemory
    roles = net.hardware_inventory.nodes[0].positions
    used = {b.position for patch in bindings for b in patch}
    assert len(used) == sum(len(patch) for patch in bindings)
    assert all(roles[i] == "data" for i in used)
    assert all(slot.is_empty for i, slot in enumerate(memory.mem_positions) if i not in used)


@pytest.mark.parametrize("basis", ["Z", "X"])
@pytest.mark.parametrize("flipped", ["P", "Q"])
def test_logical_flip_is_local_to_one_patch(multipatch, basis, flipped):
    net, leases, service = multipatch(noisy=False)
    patches = {name: leases.acquire(1, name, WIDTH) for name in ("P", "Q")}
    _check_unused(net, *patches.values())
    first = {name: _project(service, patch, basis) for name, patch in patches.items()}
    # One processor executes two 1,000 ns resets and two 85,900 ns rounds.
    assert ns.sim_time() == (173_800 if basis == "Z" else 183_800)

    _flip(service, patches[flipped], basis)
    for name, patch in patches.items():
        assert _bits(_run(service, patch, "second", ROUND)) == first[name]
    for name, patch in patches.items():
        assert _parity(_read(service, patch, basis), basis) == int(name == flipped)
    _check_unused(net, *patches.values())


@pytest.mark.parametrize("basis", ["Z", "X"])
def test_reuse_after_readout_preserves_other_logical_one(multipatch, basis):
    net, leases, service = multipatch(noisy=False)
    p = leases.acquire(1, "P", WIDTH)
    q = leases.acquire(1, "Q", WIDTH)
    spectator = leases.acquire(1, "spectator", 1)
    marker = ProgramTemplate("marker", 1, (
        (Instruction("init", (0,)),),
        (Instruction("x", (0,)),),
    ))
    _run(service, spectator, "mark", marker)
    _project(service, p, basis)
    _flip(service, p, basis)
    first_q = _project(service, q, basis)
    _flip(service, q, basis)
    retired = _read(service, p, basis)
    assert _parity(retired, basis) == 1

    closed = leases.release(p)
    ns.sim_run()
    assert set(closed.result(timeout=0).touched) == set(p)
    assert ns.sim_time() == retired.finished_ns + 1_000
    # Inspect the physical cleanup before a fresh initialization can mask it.
    processor = net.nodes["QPU_1"].qmemory
    for binding in p:
        qubit, = processor.peek(binding.position, skip_noise=True)
        assert ns.qubits.fidelity(qubit, ns.s0, squared=True) == pytest.approx(1)
    replacement = leases.acquire(1, "P", WIDTH)
    assert [b.position for b in replacement] == [b.position for b in p]
    assert replacement[0].epoch > p[0].epoch
    _project(service, replacement, basis)
    fresh = _read(service, replacement, basis)
    assert _parity(fresh, basis) == 0 and _parity(retired, basis) == 1
    assert {r.measurement_id for r in retired.records}.isdisjoint(r.measurement_id for r in fresh.records)
    assert _bits(_run(service, q, "second", ROUND)) == first_q
    assert _parity(_read(service, q, basis), basis) == 1
    assert _bits(_run(service, spectator, "check", templates.measure_data(1, [0]))) == {"d0": 1}
    _check_unused(net, replacement, q, spectator)
