# NetSquid models and event lifetimes

## Choose the execution path

| Model | Entry point | First check |
| --- | --- | --- |
| Trapped-ion repeater | [IonTrapSimulation](../../qnpack/oneG/iontrap.py) | `start` selects SPARSEDM. Trace `network_setup` through BSM and repeater nodes to `setup_datacollector`. Match the chain and noise assumptions before comparing [analytic rate](../../qnpack/oneG/theo_rate.py) or [fidelity](../../qnpack/oneG/theo_fid.py). |
| All-photonic repeater | [APESimulation](../../qnpack/APE/allphotonic.py) | `cal_fidelity` selects STAB. Check graph-state branches, tree settings and loss at the emitter, fiber and measurement stages. Compare attempted and successful runs separately. |
| Distributed circuits | [DQCSimulation](../../qnpack/dqc/simulation.py) | The constructor sets the process-wide formalism from [configuration](../../qnpack/dqc/config.py). KET supports general operations. STAB requires a compatible Clifford circuit. |

For a repeater change start with one small topology, a lossless limit and one enabled noise source. Compare fidelity and success rate to a matched reference. Preserve the input YAML, record actual accepted trials, and bound attempts when conditioning on success. DQC tests exercise some shared components but do not validate whole repeater chains.

## Trace one entanglement attempt

1. Follow [network construction](../../qnpack/dqc/network/builder.py) through the direct or switched path. Record actual channel lengths after overrides. Topology metadata and simulated length can differ.
2. Inspect [ChannelParams](../../qnpack/dqc/network/channels.py). Fiber length is in km and speed in km/s. A 10 m one-way path at 200,000 km/s takes 50 ns. The clock and return photon each contribute delay. Check the BSM window against the actual arrivals and next clock tick.
3. Separate initial loss `p_loss_init` from attenuation `p_loss_length` in dB/km. For a single segment the survival probability is `(1 - p_init) * 10**(-alpha_db_per_km * length_km / 10)`. The `time_independent` setting controls depolarization. It does not convert attenuation to a probability. Review [switch wiring](../../qnpack/dqc/models/switch_node_builder.py) for repeated QFC loss or repeated per-photon noise.
4. Track both endpoints across failed emission, BSM feedback and the next attempt. A missing photon must leave peers agreeing on the retry. Compare herald time to the later endpoint's corrected readiness in [EntanglementTimingTracker](../../qnpack/dqc/protocols/entanglement_timing.py).
5. Confirm the [controller](../../qnpack/dqc/protocols/controller.py) and [BSM](../../qnpack/dqc/protocols/bsm.py) stop their clocks. Distinguish an empty queue waiting for progress from an infinite stream of maintenance ticks. Inspect active QPUs and signal recipients before increasing timeouts.

NetSquid simulation time is in ns here. Reset at independent trial boundaries. A helper that changes formalism, runs the event loop or resets simulation state affects other users of that process. Check the effective formalism after network construction, especially in calibration wrappers.

## Local FT execution

P1.3 implements a local Clifford subset of I05, I07 and I18. The [templates](../../qnpack/ft/codes/surface_code/templates.py) contain immutable instructions and output keys. Each template is one parallel batch. Layer boundaries group disjoint gates, and the next gate starts as soon as its own operands are available. A feedback decision or synchronization barrier requires another submission.

- The runner selects STAB and seeds the simulation before opening a [native session](../../qnpack/ft/execution/netsquid_stab.py). The runner alone drives the simulation clock. The adapter uses private processors by default and creates a fresh native program per dispatch. NetSquid owns the live state and noise. A masked profile retains instruction durations.
- Create one [execution service](../../qnpack/ft/execution/service.py) per shot with the caller's live lease check and simulation clock. Supply a binding tuple indexed by template position. Every entry carries a physical QPU, position, lease and epoch. Initialize before use under each new lease. A reset starts a new physical lifetime. Optional directed CNOT edges constrain local coupling.
- Queue submissions per processor. Other QPUs can run concurrently. A repeated program ID with identical content returns its existing future. Records are ordered by template key and namespaced by run, session and program. Physical readout times come from the per-operand schedule. The service publishes a complete batch at the processor callback. Never wait on a pending future from the simulator thread.
- Canceling a queued request leaves active batches intact. Canceling active work fences the shot and drains it at batch boundaries. Close the service in cleanup, driving any remaining events from the runner. The service checks epochs again on completion. Backend failures invalidate the shot.
- The local adapter has no factory or remote state handoff. The distributed experiment delivers Bell halves to its own processors and dispatches node templates there. The service rejects submissions that require Bell handoff. The current service takes explicit QPU inventories and a caller-owned lease predicate. Automatic allocation, the logical runtime and external worker protocols remain separate milestones.

P1.5.3 adds [DQC borrowing](dqc.md#borrow-network-processors-for-a-local-patch).
The backend accepts a live `borrowed_processors` mapping keyed by QPU ID.
Keep it local to the worker. Validate the entire mapping before claiming
processors. A session token on each component prevents overlapping claims.
The session observes program completion and failure independently of existing
network callbacks and removes both handlers before publishing each result.
Close resets only private processors. See the
[exclusive dispatch tests](../../tests/test_ft_borrowed_processors.py).

P1.4 uses one local session per supported single-patch or monolithic corridor trial in the sibling repository. The ideal corridor alone requests `QpuSpec.untimed_reference=True` with zero durations, zero noise and no padding. NetSquid can drop parallel measurement results at zero physical duration, so that validated mode uses ideal instructions. For ordinary noiseless simulations use `profile.without_noise()` to retain all timings.

The optional `ft` extra installs the tested Stim and PyMatching versions for decoding. Run `"$PY" -m pip install -e '.[ft]'` from the core checkout if needed. Physical DQC and the local native STAB service do not require these decoder packages.

Use the [recording double](../../tests/test_ft_service.py) for malformed receipts and lifecycle tests, [native session tests](../../tests/test_ft_stab_session.py) for queued and overlapping submissions and [processor tests](../../tests/test_ft_native.py) for physical channels and timing. The sibling's `tests/test_ft_native_parity.py` under `express/fault-tolerant` exercises a full timed distance-three corridor trial through the existing decoder.

## Focused checks

From the repository root with the interpreter set in [AGENTS.md](../../AGENTS.md), use `"$PY" -m pytest -q tests/test_entanglement_timing.py` for retries, units and result aggregation. For lifecycle changes add `tests/test_clock_teardown.py`. For shared Bell-state corrections use `tests/test_magic_entanglement.py::test_current_ket_bsm_success_state_matches_magic`. See [DQC checks](dqc.md) for standalone scenarios.
