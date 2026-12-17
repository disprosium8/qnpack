# QNPack core

This repository owns reusable simulation code. The sibling `qnpack-dev` repository contains experiments and calibration. Keep the core importable without that checkout. Start with the relevant entry in [simulation knowledge](docs/simulation-knowledge/index.md).

Use the user's simulation interpreter. On a workstation with the standard qn-sim environment, set `PY=${QN_SIM_PYTHON:-"$HOME/.virtualenvs/qn-sim/bin/python3"}`. Examples use `"$PY"`. If absent, use the project's configured Python 3.12 environment. Check `"$PY" -c 'import sys, qnpack; print(sys.executable, qnpack.__file__)'` from the intended directory, especially with editable installs or worktrees. Keep the existing environment unless the task calls for dependency changes.

## Working agreements

- Follow [NetSquid and repeaters](docs/simulation-knowledge/netsquid.md) or [DQC execution and tests](docs/simulation-knowledge/dqc.md) for the affected path. Check actual code and configuration when documentation differs.
- Preserve physical-mode CLI, imports and result semantics during refactors. Confirm topology capacity and required settings before scheduling work.
- Run focused tests first. Several factory checks are standalone scripts with working-directory side effects. Report simulations separately from unit checks, including timeouts and omissions.

## Delegation

Handle small tasks directly. For substantial simulation tasks, delegate to the relevant specialist when available. Use a second perspective for changes spanning domains and independent validation for scientific claims. If personal agents are unavailable, follow the same references directly.

- `netsquid-expert` handles event lifetimes, hardware models, channels, calibration and repeaters.
- `dqc-expert` handles circuit frontends, protocol execution, EPR supply and scheduling.
- `stim-qec-expert` handles surface codes, lattice surgery, Stim and decoding.
- `qnpack-integrator` handles shared APIs, migration and state ownership across packages.
- `simulation-validator` independently checks modeling assumptions, evidence and regressions.

The lead assigns files to one writer each, coordinates worker counts across simulations and integrates results. Use at most three concurrent specialists by default. Give each the relevant checkout, question, constraints and expected evidence. Avoid parallel sweeps competing for the same CPUs or output files.

Read the sibling's `AGENTS.md` when working across repositories. Keep generated results and local paths out of source changes. When a change establishes a durable invariant, update its owning reference or architecture document and link the regression test. Distinguish proposed behavior from released code.
