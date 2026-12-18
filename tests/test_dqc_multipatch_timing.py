"""V50. Serialized patches on A, concurrent work on B, idle C."""

from collections import defaultdict

import netsquid as ns
from netsquid.components.models.qerrormodels import T1T2NoiseModel
import pytest

from qnpack.ft.codes.surface_code import SurfaceCodeLayout, templates
from qnpack.ft.execution import ProgramRequest
from tests.multipatch_support import multipatch


# Reference d=3 schedule, measured from each data qubit's final CX to readout.
REFERENCE_TAIL_NS = (58_500, 47_800, 15_700, 26_400, 15_700, 5_000, 26_400, 5_000, 26_400)


def _trace_storage(monkeypatch, processor, positions, coherence):
    """Record actual T1/T2 exposure per qubit, preserving the local noise draws."""
    calls = defaultdict(list)
    models = [processor.mem_positions[i].models["noise_model"] for i in positions]
    if coherence is None:
        assert all(m is None for m in models)
        return calls
    # One model can cover both patches. Never wrap it twice or clear P's
    # history when Q finishes on the same processor.
    for model in {id(m): m for m in models}.values():
        assert isinstance(model, T1T2NoiseModel)
        assert (model.properties["T1"], model.properties["T2"]) == coherence

        def record(qubits, delta_time=0, original=model.error_operation, **kwargs):
            if delta_time:
                for qubit in qubits:
                    calls[id(qubit)].append((ns.sim_time(), delta_time))
            return original(qubits, delta_time=delta_time, **kwargs)

        monkeypatch.setattr(model, "error_operation", record)
    return calls


@pytest.mark.parametrize("noisy", [False, True], ids=["masked", "noisy"])
def test_same_qpu_queue_and_cross_qpu_wait(multipatch, monkeypatch, noisy):
    net, leases, service = multipatch(noisy=noisy)
    layout = SurfaceCodeLayout(3)
    init = templates.initialize(layout.total_qubits)
    cycle = templates.patch_round(layout)
    homes = {"P": 1, "Q": 1, "R": 2}
    patches = {name: leases.acquire(qid, name, layout.total_qubits) for name, qid in homes.items()}
    assert {b.position for b in patches["P"]}.isdisjoint(b.position for b in patches["Q"])
    data = {name: [b.position for b in patch[:layout.num_data_qubits]]
            for name, patch in patches.items()}
    assert data["P"] == data["R"]
    processors = {qid: net.nodes[f"QPU_{qid}"].qmemory for qid in (1, 2, 3)}
    calls = {
        1: _trace_storage(monkeypatch, processors[1], data["P"] + data["Q"],
                          (600_000_000, 60_000_000) if noisy else None),
        2: _trace_storage(monkeypatch, processors[2], data["R"],
                          (200_000, 150_000) if noisy else None),
    }
    preps, rounds, tails, completed = {}, {}, {}, []

    def on_completion(name):
        # delta_time reads the idle interval without triggering the channel.
        tails[name] = processors[homes[name]].delta_time(data[name])
        completed.append((name, ns.sim_time(), {n for n, f in rounds.items() if f.done()}))

    for name, qid in homes.items():
        preps[name] = service.submit(ProgramRequest(
            "run", name, f"init-{name}", qid, init, patches[name]))
        rounds[name] = service.submit(ProgramRequest(
            "run", name, f"round-{name}", qid, cycle, patches[name]))
        rounds[name].add_done_callback(lambda _, patch=name: on_completion(patch))

    assert ns.sim_time() == 0
    assert processors[1].busy and processors[2].busy and not processors[3].busy
    assert not preps["Q"].running() and not preps["Q"].done()
    ns.sim_run()
    barrier = ns.sim_time()
    assert barrier == 173_800
    assert completed == [
        ("R", 43_450, {"R"}),
        ("P", 86_900, {"R", "P"}),
        ("Q", 173_800, {"R", "P", "Q"}),
    ]

    for name, start, prepared, finish in (
        ("P", 0, 1_000, 86_900),
        ("Q", 86_900, 87_900, 173_800),
        ("R", 0, 500, 43_450),
    ):
        prep = preps[name].result(timeout=0)
        result = rounds[name].result(timeout=0)
        assert (prep.started_ns, prep.finished_ns) == (start, prepared)
        assert (result.started_ns, result.finished_ns) == (prepared, finish)
        assert len(result.records) == 8
        assert set(result.touched) == set(patches[name])

        # P waits for Q's entire program. R waits for the rest of P and all
        # of Q. Each data position also idles from its last CX until local
        # completion. NetSquid applies both intervals lazily on first access.
        qid = homes[name]
        processor = processors[qid]
        positions = data[name]
        expected = [tail // 2 if name == "R" else tail for tail in REFERENCE_TAIL_NS]
        assert tails[name] == expected
        elapsed = [tail + (barrier - finish) for tail in expected]
        assert processor.delta_time(positions) == elapsed
        qubits = processor.peek(positions)
        assert all(q is not None for q in qubits)
        for qubit, dt in zip(qubits, elapsed, strict=True):
            exposures = [charge for charge in calls[qid][id(qubit)] if charge[0] >= finish]
            assert exposures == ([(barrier, dt)] if noisy else [])
        assert processor.delta_time(positions) == [0] * len(positions)
        prior = [len(calls[qid][id(q)]) for q in qubits]
        assert processor.peek(positions) == qubits
        assert [len(calls[qid][id(q)]) for q in qubits] == prior

    for entry in net.hardware_inventory.nodes:
        for position, role in zip(processors[entry.qpu_id].mem_positions, entry.positions, strict=True):
            if role == "communication" or entry.qpu_id == 3:
                assert position.is_empty
                assert position.time_last_access is None
