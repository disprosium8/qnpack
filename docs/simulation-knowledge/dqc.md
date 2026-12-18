# DQC execution and regression guide

## Trace a command

- [sim.py](../../qnpack/dqc/sim.py) owns CLI parsing and re-exports `DQCSimulation`. [simulation.py](../../qnpack/dqc/simulation.py) owns job dispatch and the shot lifecycle. Supply explicit parameter, base, topology and output paths for fixture runs. Inspect `start_from_labeled` when the caller supplies a partitioned payload.
- Follow [frontends](../../qnpack/dqc/frontends) through [labeling](../../qnpack/dqc/labeling/__init__.py), [validation](../../qnpack/dqc/models/validation.py) and [DQCProtocol](../../qnpack/dqc/protocols/core.py). Check QPU IDs, qubit and classical register order and angle conventions at each conversion. Compare output through the frontend's collection path.
- Use [topology](../../qnpack/dqc/network/topology.py) for physical capacity. [Required configuration](../../qnpack/dqc/config.py) distinguishes BSM delivery from magic delivery. Magic requires a finite nonnegative delay and a disabled factory. Treat perfect delivery as a control when evaluating noisy BSM behavior.

## Inspect QPU hardware before construction

P1.5.1 adds [configuration resolution](../../qnpack/dqc/hardware/resolution.py).
The DQC runner still builds legacy processors. It rejects named catalogs at
startup until the builders can consume the inventory. From the repository
root, inspect the [synthetic fixture](../../tests/configs/hardware_profiles.yml)
without starting a simulation.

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

Run [catalog](../../tests/test_hardware_catalog.py) and
[topology](../../tests/test_hardware_inventory.py) checks with the
[DQC](../../tests/test_dqc_hardware_baseline.py) and
[processor](../../tests/test_qpu_hardware_baseline.py) baselines. Strict expected
failures isolate two existing defects. Session closure discards an unrelated
qubit on a borrowed processor. A timeout in the ordinary DQC sweep contributes
an all-zero result, while the pre-labeled path drops that shot.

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

The slot test runs the tket shot in-process so both the fault injection and the log handler reach the protocol. The distribution scripts exercise spawned workers.

For the last row compare total variation distance against independent baseline runs. Keep the budget and sample sizes visible. A modal bitstring can fluctuate on a flat distribution. `_run_one` draws fresh randomness and hashes NetSquid RNG state. The hash cannot replay a shot. `_parallel_settings` rejects `sim.starting_seed`. Report discarded hangs separately from successes because `_execute_jobs` may omit them from returned rows.
