# DQC execution and regression guide

## Trace a command

- [sim.py](../../qnpack/dqc/sim.py) owns CLI parsing and re-exports `DQCSimulation`. [simulation.py](../../qnpack/dqc/simulation.py) owns job dispatch and the shot lifecycle. Supply explicit parameter, base, topology and output paths for fixture runs. Inspect `start_from_labeled` when the caller supplies a partitioned payload.
- Follow [frontends](../../qnpack/dqc/frontends) through [labeling](../../qnpack/dqc/labeling/__init__.py), [validation](../../qnpack/dqc/models/validation.py) and [DQCProtocol](../../qnpack/dqc/protocols/core.py). Check QPU IDs, qubit and classical register order and angle conventions at each conversion. Compare output through the frontend's collection path.
- Use [topology](../../qnpack/dqc/network/topology.py) for physical capacity. [Required configuration](../../qnpack/dqc/config.py) distinguishes BSM delivery from magic delivery. Magic requires a finite nonnegative delay and a disabled factory. Treat perfect delivery as a control when evaluating noisy BSM behavior.

## Inspect QPU hardware before construction

Use [configuration resolution](../../qnpack/dqc/hardware/resolution.py) to
inspect the [synthetic fixture](../../tests/configs/hardware_profiles.yml)
from the repository root without starting a simulation.

```python
from qnpack.dqc.hardware import load_hardware

point = load_hardware("tests/configs/hardware_profiles.yml", base_dir="qnpack/dqc")
for node in point.inventory.nodes:
    print(node.node_id, node.qpu_id, node.profile_name, node.assignment_source)
```

- Use `load_hardware` or `Config` when reading YAML. A plain dictionary cannot
  recover overwritten duplicate keys. The [catalog](../../qnpack/dqc/hardware/catalog.py)
  checks every profile. The [inventory](../../qnpack/dqc/hardware/inventory.py)
  checks assignment targets against exact QNode IDs and indexes position roles
  by qubit ID minus one. A and C use the default `reference` and B uses `fast`.
- For sweeps, pass a Config or mapping and topology data to `hardware_sweep`.
  Use a field such as `hardware.profiles.fast.gates.two_q_error` to change all
  QPUs sharing that profile. Network fields such as `photon_loss` remain separate.
  Each point has its own parameter snapshot. `point.manifest()` records hardware
  values, hashes, position roles and assignment sources.
- Legacy DQC uses independent depolarization on operands, serialized computation
  and finite coherence times even at `1e15` ns. Standalone FT experiment inputs
  have a separate resolver and noise convention. Use `profile.as_ft_profile()`
  only for compatible parallel STAB profiles with a joint Pauli CNOT channel.
  The unpadded d=3 round takes 296,800 ns on legacy DQC and 85,900 ns on the
  native reference, excluding initialization.
- For a resolved legacy `HardwarePoint`, the [builder](../../qnpack/dqc/network/topology.py)
  applies the profile's numeric values to a copy. This keeps the processor
  and emission model consistent with the manifest when YAML or a sweep
  supplies numeric strings. The original inputs remain available for replay.
  The direct builders also reject the obsolete `logical.hardware_profile_file`
  setting. See the [V40 tests](../../tests/test_dqc_network_hardware.py).

Run [catalog](../../tests/test_hardware_catalog.py) and
[topology](../../tests/test_hardware_inventory.py) checks with the
[DQC](../../tests/test_dqc_hardware_baseline.py) and
[processor](../../tests/test_qpu_hardware_baseline.py) baselines. One strict
expected failure tracks the reporting defect. A timeout in the ordinary DQC
sweep contributes an all-zero result, while the pre-labeled path drops that shot.

### Replay a hardware sweep

The [V48 regression](../../tests/test_dqc_network_hardware.py) runs an
original point, one override and the original point again. A inherits
`reference`, C selects it explicitly and B uses `fast`. A fresh network
and lease epoch start each point. The runner keeps one clock and compares
elapsed time relative to each start. Each QPU initializes a d=3 patch and
executes one unpadded STAB round.

| Change to `reference` | A and C completion | B completion | B wait |
| --- | ---: | ---: | ---: |
| Original or replay | 86,900 ns | 43,450 ns | 43,450 ns |
| CNOT error probability from 0.0001 to 0.02 | 86,900 ns | 43,450 ns | 43,450 ns |
| CNOT duration from 10,700 to 11,700 ns | 93,900 ns | 43,450 ns | 50,450 ns |

Compare JSON manifests, effective channels, mutable model identities,
lease validity and timings. Noisy syndrome bits can vary. The manifest
describes local hardware. Full shot replay also needs the circuit, channel
settings, random state and runtime events.

Run both cases with `"$PY" -m pytest -q tests/test_dqc_network_hardware.py -k shared_profile_sweep`.

## Construct a network for local STAB programs

P1.5.2 adds a keyword-only `processor_factory` to the existing
[network](../../qnpack/dqc/network/builder.py) and
[topology](../../qnpack/dqc/network/topology.py) builders. The caller selects
the formalism. Run this example in a fresh process from the repository root.

```python
import netsquid as ns
from qnpack.common.config import Config
from qnpack.dqc.hardware import make_stab_processor
from qnpack.dqc.network import build_network, load_topology

cfg = Config("tests/configs/hardware_profiles.yml")
topology = load_topology(cfg.topology.file, base_dir="qnpack/dqc")
ns.set_qstate_formalism(ns.QFormalism.STAB)
net, nodes, bsms, controller, qpu_info, bsm_info = build_network(
    cfg, topology, processor_factory=make_stab_processor,
)
for node, entry in zip(nodes, net.hardware_inventory.nodes, strict=True):
    spec = entry.as_qpu_spec()
    print(entry.node_id, node.qmemory.name, entry.profile_name, spec.profile.dur_cnot_ns)
```

The first argument can also be a resolved `HardwarePoint` from a sweep.
Each [factory call](../../qnpack/dqc/hardware/processor.py) receives the DQC
processor name and the exact inventory entry. It returns one fresh processor,
which becomes `node.qmemory`. The same constructor works standalone. Call
`entry.as_qpu_spec()` for its local model, ID and capacity. A spec contains
no live processor references.

Keep the legacy constructor for physical circuits and EPR delivery. Named
profiles qualify local STAB instructions only. The network preserves BSM and
factory ports, but the STAB constructor supplies no emission gate.
`DQCSimulation` rejects named catalogs until the protocols support them.
See the [processor validation](../../tests/test_hardware_processor.py) and
[network wiring and timing](../../tests/test_dqc_network_hardware.py) tests.

## Borrow network processors for a local patch

P1.5.3 opens one [execution service](../../qnpack/dqc/hardware/session.py)
across all the network's QPUs. Continue the example above in the same process.
The fixture grants a single lease for the 17 data-region positions needed
by a distance-three patch on A. An allocator can supply a changing lease
predicate in place of this fixed membership check.

```python
from qnpack.dqc.hardware import open_stab_service
from qnpack.ft.codes.surface_code import SurfaceCodeLayout, templates
from qnpack.ft.execution import PositionBinding, ProgramRequest

layout = SurfaceCodeLayout(3)
patch = tuple(PositionBinding(1, pos, "patch-A", 1) for pos in range(20, 37))
service = open_stab_service(net, run_id="trial", session_id="local", is_live=patch.__contains__)
try:
    init = service.submit(ProgramRequest(
        "trial", "A", "init", 1, templates.initialize(layout.total_qubits), patch))
    cycle = service.submit(ProgramRequest(
        "trial", "A", "round", 1, templates.patch_round(layout), patch))
    ns.sim_run()
    assert init.result(timeout=0).finished_ns == 1_000
    result = cycle.result(timeout=0)
    assert result.finished_ns == 86_900 and len(result.records) == 8
finally:
    service.close().result(timeout=0)
```

Only the outer runner drives time. This isolated example has no other workers
or timers. In a live runner, stop at the required boundary and let active
programs drain before inspecting the close future. Keep leases live through
completion. Successful detach leaves the processor and its stored qubits
with the network. Initialize positions explicitly under each new lease.

Keep all submissions on the service while borrowed. Registration prevents
another service from claiming those processors. Direct NetSquid calls bypass
this protection. Leave communication positions, EPR workers and circuit
dispatch idle. On failed drain, discard the shot and let the network owner
perform teardown.

The [borrowing tests](../../tests/test_dqc_borrowed_stab.py) cover spectator
state, lease epochs, cancellation and independent timers. The
[two-QPU tests](../../tests/test_dqc_heterogeneous_timing.py) start both patches
at zero. The fast patch completes at 43,450 ns and the reference at 86,900 ns.
NetSquid applies each fast data qubit's outstanding local idle time plus the
43,450 ns wait once at its next access. Avoid adding a second memory channel.

## Verify multiple patches on one QPU

For P1.5.3a (V50), set `cfg.topology.file = "topology/topology_ft_100d_20c.json"`
before the `load_topology` call above. The [larger topology](../../qnpack/dqc/topology/topology_ft_100d_20c.json)
keeps the wiring and the 20 communication positions (0–19) on each QPU.
It expands the data region to positions 20–119. Use inventory roles when
binding patches. Local STAB gates assume unrestricted connectivity. The
listed interface CNOT pairs describe the original communication links.

Each d=3 patch occupies nine data and eight syndrome positions. The
[topology checks](../../tests/test_dqc_ft_topology.py) and
[capacity tests](../../tests/test_dqc_multipatch_leases.py) cover three cases.

| Per-QPU data region | Reserved workspace | Resident patches | Spare positions |
| --- | ---: | ---: | ---: |
| 20 (unchanged physical control) | 0 | 1 | 3 |
| 100 | 0 | 5 | 15 |
| 100 | 23 | 4 | 9 |

The 23 positions are the extra footprint of a gap-zero corridor beyond its
two operands. The [test fixture](../../tests/multipatch_support.py) reserves
that space without running surgery. It supplies a deterministic lease table
to the existing service. The general allocator remains P2 work.

The [logical tests](../../tests/test_dqc_multipatch_logical.py) check both
measurement bases, separate syndrome records and safe reuse after reset.
The [timing tests](../../tests/test_dqc_multipatch_timing.py) queue two
patches on A and run a third on B. A executes its programs in sequence.
At the 173,800 ns barrier, the first patch on A has waited 86,900 ns and
the patch on B has waited 130,350 ns. Check each wait together with the
individual data qubit's local idle time on first access.

Run V50 from the repository root with `PY` set as in [AGENTS.md](../../AGENTS.md).

```sh
"$PY" -m pytest -q tests/test_dqc_ft_topology.py tests/test_dqc_multipatch_*.py
```

## Trace a pooled pair

For lifecycle details read [architecture sections 4 and 6](../../qnpack/dqc/ARCHITECTURE.md). Check the following transitions in both endpoints.

1. The controller leases a BSM for a generation round. Check [factory](../../qnpack/dqc/protocols/epr_factory.py) conflict scheduling, reserved positions, dedicated ports and termination when a pool drains.
2. The controller directs slot consumption. Local selection on each side can diverge during refill. Check slot identity, [age and fidelity](../../qnpack/dqc/protocols/fidelity.py), and single consumption in [EPRPairPool](../../qnpack/dqc/protocols/epr_pool.py).
3. [QPUProtocol](../../qnpack/dqc/protocols/qpu.py) resolves compiler communication positions to live memory. Do not rebind a live mapping. Trace corrections, measurement and release. Cisco releases on measurement. For tket, `ejpp_start` and `ejpp_end_link` release locally. The `ejpp_end` operand identifies a remote position.
4. Wait for active QPUs only. Check [clock teardown](netsquid.md) and distinguish prefill time from circuit latency and total generation work.

## Test from the repository root

Set `PY` as in [AGENTS.md](../../AGENTS.md). This focused group exercises configuration, decay, slot mechanics, scheduling, retry timing and simulated lengths.

```sh
"$PY" -m pytest -q tests/test_dqc_explicit_config.py tests/test_fidelity.py \
  tests/test_epr_pool.py tests/test_refill_scheduler.py tests/test_entanglement_timing.py
```

Add `tests/test_magic_entanglement.py`, `tests/test_clock_teardown.py` or `tests/test_epr_factory_integration.py` when touching the respective paths. These include simulator runs.

Launch the relevant standalone scripts as separate processes with `"$PY" tests/<filename>`. They have main entry points and several change working directory at import. They can write run artifacts. Check the scenario output and exit status.

| Question | Standalone files in [tests](../../tests) |
| --- | --- |
| Can we prefill within topology capacity? | `test_prefill_smoke.py`, `test_comm_qubit_constraints.py` |
| Does deliberately mismatching slots trigger detection? | `test_slot_agreement.py` |
| Do baseline and pooled runs complete? | `test_e2e_factory.py` |
| Are output distributions consistent for tket and Cisco? | `test_pool_tvd.py`, `test_cisco_factory.py` |

P1.5.5 strengthens the physical regression checks in V24.

- Set `circuit.mode` and the matching source together. The [Grover checks](../../tests/grover_support.py)
  verify output columns, recompute the histogram and reject discarded shots.
  The [clock tests](../../tests/test_clock_teardown.py) exercise Cisco and
  pytket with the factory enabled and disabled.
- Run the slot and [capacity probes](../../tests/test_comm_qubit_constraints.py)
  in the controller's process so the injected fault, layout capture and log
  handler see the actual circuit. With only two communication positions per
  QPU, the three-QPU fixture uses both slots on QPU 1. Neither link can
  reserve a pool. The circuit runs on demand.
- The distribution tests exercise spawned workers. In the [factory checks](../../tests/test_epr_factory_integration.py),
  read `_last_protocol.subprotocols[name].epr_factory.stats` by endpoint
  name. These are final-shot counters. Summing across endpoints can count
  both halves of one pair.

Compare total variation distance against independent baseline runs. Keep the budget and sample sizes visible. A modal bitstring can fluctuate on a flat distribution. `_run_one` draws fresh randomness and hashes NetSquid RNG state. The hash cannot replay a shot. `_parallel_settings` rejects `sim.starting_seed`. Report discarded hangs separately from successes because `_execute_jobs` may omit them from returned rows.
