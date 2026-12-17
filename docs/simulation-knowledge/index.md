# Simulation knowledge for QNPack

| Starting question | First reference | Code to inspect |
| --- | --- | --- |
| Why did this run stall or change fidelity? | [NetSquid and repeaters](netsquid.md) | [Network construction](../../qnpack/dqc/network/builder.py) and [protocols](../../qnpack/dqc/protocols) |
| How does a circuit acquire and release EPR pairs? | [DQC execution and tests](dqc.md) | [Simulator architecture](../../qnpack/dqc/ARCHITECTURE.md) sections 3–8 |
| Which configuration controls this behavior? | [DQC parameters](../../qnpack/dqc/parameters.yml) | [Config validation](../../qnpack/dqc/config.py) and [topology](../../qnpack/dqc/network/topology.py) |

In the sibling `qnpack-dev` checkout, open `docs/simulation-knowledge/validation.md` for calibration comparisons, `qec.md` for simulation backends or `integration.md` for the proposed logical runtime. These are optional development references. The core package has no runtime dependency on them.

These notes reflect core revision `0e4868f`. For changed behavior, compare the relevant source and tests with that baseline. Update the affected fact and its evidence together. Leave full derivations in the architecture document.
