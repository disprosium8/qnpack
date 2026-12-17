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

## Focused checks

From the repository root with the interpreter set in [AGENTS.md](../../AGENTS.md), use `"$PY" -m pytest -q tests/test_entanglement_timing.py` for retries, units and result aggregation. For lifecycle changes add `tests/test_clock_teardown.py`. For shared Bell-state corrections use `tests/test_magic_entanglement.py::test_current_ket_bsm_success_state_matches_magic`. See [DQC checks](dqc.md) for standalone scenarios.
