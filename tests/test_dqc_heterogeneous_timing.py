"""V47. Two borrowed d=3 patches share a clock and retain local memory noise."""

from collections import Counter
from pathlib import Path

import netsquid as ns
from netsquid.components.models.qerrormodels import T1T2NoiseModel
import pytest

from qnpack.common.config import Config
from qnpack.dqc.hardware import make_stab_processor, open_stab_service
from qnpack.dqc.network import build_network, load_topology
from qnpack.ft.codes.surface_code import SurfaceCodeLayout, templates
from qnpack.ft.execution import PositionBinding, ProgramRequest


TESTS = Path(__file__).resolve().parent
DATA = list(range(20, 29))
# Time from each data qubit's final CNOT to completion of the unpadded
# fast round. Every instruction in the reference fixture takes twice as long.
FAST_TAIL_NS = (29_250, 23_900, 7_850, 13_200, 7_850, 2_500, 13_200, 2_500, 13_200)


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


def _network(fast_id, noisy):
    cfg = Config(TESTS / "configs/hardware_profiles.yml")
    if fast_id == 1:
        cfg.hardware.assignments = {"LBNL-A": "fast"}
    elif fast_id is None:
        del cfg.hardware["assignments"]
    if not noisy:
        for profile in cfg.hardware.profiles.values():
            profile.memory.update(T1=0, T2=0)
            profile.gates.update(one_q_error=0, two_q_error=0, reset_error=0, measurement_error=0)
    topology = load_topology(cfg.topology.file, TESTS.parent / "qnpack" / "dqc")
    net, nodes, *_ = build_network(cfg, topology, processor_factory=make_stab_processor)
    return net, {qid: node.qmemory for qid, node in enumerate(nodes, 1)}


def _observe_memory(monkeypatch, processor, coherence):
    """Count actual storage intervals while preserving NetSquid noise draws."""
    calls = Counter()
    # Several positions can share one model. Wrap each model only once.
    models = [processor.mem_positions[pos].models["noise_model"] for pos in DATA]
    if coherence is None:
        assert all(model is None for model in models)
        return calls
    for model in {id(m): m for m in models}.values():
        assert isinstance(model, T1T2NoiseModel)
        assert (model.properties["T1"], model.properties["T2"]) == coherence

        def traced(qubits, delta_time=0, original=model.error_operation, **kwargs):
            if delta_time:
                calls.update((id(q), delta_time) for q in qubits)
            return original(qubits, delta_time=delta_time, **kwargs)

        monkeypatch.setattr(model, "error_operation", traced)
    return calls


@pytest.mark.parametrize("noisy", [False, True], ids=["masked", "noisy"])
@pytest.mark.parametrize("fast_id", [2, 1, None], ids=["fast-B", "fast-A", "both-reference"])
def test_concurrent_rounds_and_barrier_wait(fast_id, noisy, monkeypatch):
    net, processors = _network(fast_id, noisy)
    layout = SurfaceCodeLayout(3)
    init = templates.initialize(layout.total_qubits)
    cycle = templates.patch_round(layout)
    bindings = {
        qid: tuple(PositionBinding(qid, pos, f"patch-{qid}", 1) for pos in range(20, 37))
        for qid in (1, 2)
    }
    live = {binding for patch in bindings.values() for binding in patch}
    service = open_stab_service(net, run_id="run", session_id="abc", is_live=live.__contains__)
    initializations, rounds = {}, {}
    ready, tails, calls = {}, {}, {}

    def on_completion(qid):
        # Observe readiness at the callback without advancing the clock or
        # accessing stored data. The second completion opens the barrier.
        ready[qid] = (ns.sim_time(), {q for q, future in rounds.items() if future.done()})
        tails[qid] = processors[qid].delta_time(DATA)
        calls[qid].clear()  # Discard exposure already applied during the round.

    try:
        for qid, patch in bindings.items():
            coherence = (200_000, 150_000) if qid == fast_id else (600_000_000, 60_000_000)
            calls[qid] = _observe_memory(monkeypatch, processors[qid], coherence if noisy else None)
            initializations[qid] = service.submit(
                ProgramRequest("run", "prep", f"init-{qid}", qid, init, patch))
            rounds[qid] = service.submit(
                ProgramRequest("run", "check", f"round-{qid}", qid, cycle, patch))
            rounds[qid].add_done_callback(lambda _, q=qid: on_completion(q))

        assert ns.sim_time() == 0
        assert processors[1].busy and processors[2].busy and not processors[3].busy
        ns.sim_run()
        barrier = ns.sim_time()
        assert barrier == 86_900
        if fast_id is not None:
            assert ready[fast_id] == (43_450, {fast_id})
            assert ready[3 - fast_id] == (barrier, {1, 2})
        assert (barrier, {1, 2}) in ready.values()

        for qid in bindings:
            scale = 1 if qid == fast_id else 2
            prep = initializations[qid].result(timeout=0)
            result = rounds[qid].result(timeout=0)
            assert (prep.started_ns, prep.finished_ns) == (0, 500 * scale)
            assert result.started_ns == prep.finished_ns
            assert result.finished_ns == ready[qid][0] == 43_450 * scale
            assert len(result.records) == 8
            assert tuple(r.measurement_id.rsplit("/", 1)[1] for r in result.records) == cycle.output_keys
            assert tails[qid] == [t * scale for t in FAST_TAIL_NS]

            # NetSquid applies the outstanding local tail and barrier wait
            # together on first access. A second access must add no exposure.
            processor = processors[qid]
            wait = barrier - result.finished_ns
            elapsed = [t + wait for t in tails[qid]]
            assert processor.delta_time(DATA) == elapsed
            assert not calls[qid]
            qubits = processor.peek(DATA)
            assert all(q is not None for q in qubits)
            expected = Counter((id(q), dt) for q, dt in zip(qubits, elapsed, strict=True))
            assert calls[qid] == (expected if noisy else Counter())
            calls[qid].clear()
            assert processor.peek(DATA) == qubits
            assert processor.delta_time(DATA) == [0] * len(DATA)
            assert not calls[qid]
    finally:
        service.close().result(timeout=0)

    assert ns.sim_time() == 86_900
    assert all(position.is_empty for position in processors[3].mem_positions)
