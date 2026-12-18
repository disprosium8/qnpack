# Simulation knowledge for QNPack

| Starting question | First reference | Code to inspect |
| --- | --- | --- |
| Why did this run stall or change fidelity? | [NetSquid and repeaters](netsquid.md) | [Network construction](../../qnpack/dqc/network/builder.py) and [protocols](../../qnpack/dqc/protocols) |
| How does a circuit acquire and release EPR pairs? | [DQC execution and tests](dqc.md) | [Simulator architecture](../../qnpack/dqc/ARCHITECTURE.md) sections 3–8 |
| Which configuration controls this behavior? | [DQC parameters](../../qnpack/dqc/parameters.yml) | [Config validation](../../qnpack/dqc/config.py) and [topology](../../qnpack/dqc/network/topology.py) |
| Where do surface-code checks and CNOT layers come from? | [Geometry, parity and scheduling](../../qnpack/ft/codes/surface_code) | [Pure contracts](../../tests/test_ft_surface_code.py) and [physical frontend fixtures](../../tests/test_ft_frontend_baseline.py) |

The P1.1 surface-code package uses NumPy and imports no simulator. The main QNPack installation still declares NetSquid. Keep the first-fit scheduler within a reorderable syndrome substep. Input order affects the layers, idle exposure and error propagation. After changing the pure package, refresh and check the generated subset with `sync_surface_code.py` under the sibling's `express/fault-tolerant`. Processor transfers and trial lifetimes remain there.

In the sibling `qnpack-dev` checkout, open `docs/simulation-knowledge/validation.md` for calibration comparisons, `qec.md` for simulation backends or `integration.md` for the proposed logical runtime. These are optional development references. The core package has no runtime dependency on them.

The original DQC and repeater notes reflect core revision `0e4868f`. For changed behavior, compare the relevant source and tests with that baseline. Update the affected fact and its evidence together. Leave full derivations in the architecture document.
