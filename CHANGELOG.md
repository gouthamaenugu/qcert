# Changelog

All notable changes to `qcert` are documented in this file.

## [0.2.0] - Unreleased (Local Release Candidate)

### Added
- `qcert.analysis.decision`: Preregistered tail-constrained candidate decision rule (`min E[C]` subject to certified `Pr(C > B) <= alpha`, certified-infeasible fallback, explicit mass-ledger accounting, and `UNRESOLVED` handling for ambiguous/overlapping bounds).
- `qcert.analysis.tail_sim`: Exact rational (`Fraction`) evaluators for the Bocharov--Roetteler--Svore (`brs`) and `13/16` magic-state distillation (`msd`) reference models and finite/geometric witness grid search.
- `qcert decide` and `qcert compare` CLI subcommands (`qcert/cli.py`), with 259 lines of unit tests in `tests/test_decision.py`.

### Provenance Note
- The T07 decision/comparison implementation was locked for the paper's preregistered held-out evaluation at commit `e8fb6cd5e3dde5c5af264234873a424fc81cce03` (evaluation wheel `qcert-0.1.0-py3-none-any.whl`, SHA-256 `ed3e6b8a533713a8c88bd484689baa29c8b6d07ff21efdda6e214df4814f6abf`). Release `v0.2.0` packages those additions under a distinct public version and release notes without modifying historical evaluation locks or `LAUNCH_KIT_V01.md`.

## [0.1.0] - 2026-12-03

- Initial PyPI release (`ba1eefd541f4f1d36e0bf344c3fcc887327d50b5`): bidirectional OpenQASM 3 / Qiskit / Cirq <-> DeepMind Lean 4 transpiler and static extractor, sandboxed Linux `bwrap` kernel-replay verifier (`SANDBOXED_KERNEL_REPLAY` / `LOCAL_ELABORATION_AUDIT`), calibrated tail-risk demos (`qcert demo`), composite GitHub Action, badge generator, and GHCR/PyPI Trusted Publishing workflows.
