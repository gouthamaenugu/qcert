# Changelog

All notable changes to `qcert` are documented in this file.

## [0.2.0] - 2026-12-06

### Added
- `qcert.analysis.decision`: Exact rational tail-constrained candidate selection (`min E[C]` subject to `Pr(C > B) <= alpha`, tail-minimizing fallback when all candidates are certified infeasible, explicit disjoint mass-ledger accounting, matched `input_trace` enforcement by default, and `UNRESOLVED` reporting for ambiguous or overlapping bounds).
- `qcert.analysis.tail_sim`: Exact rational (`Fraction`) evaluators for the Bocharov--Roetteler--Svore (`brs`) six-candidate fallback model, `13/16` magic-state distillation (`msd`) control-cost sweep, and finite/geometric Chernoff-MGF witness grid search with conservative outward float rounding (preventing floating-point underflow below true exceedance probabilities).
- `qcert decide` and `qcert compare` CLI subcommands (`qcert/cli.py`), enforcing strict top-level JSON schema and binding supplied tail certificates strictly to their declared budget.

### Fixed
- Validated nonnegative budgets and positive attempt costs in `qcert demo` (`equal-mean`, `correlated`, `rus`), rejecting invalid negative or zero arguments cleanly with exit code 2.
- Replaced floating-point Chernoff search in `geometric_rus_tail_report` with exact rational geometric Chernoff bounds and conservative outward float rounding so large budgets (e.g., `budget=800`) never underflow to `0.0` below `(1 - p)^floor(B / c)`.
- Excluded historical internal artifacts from the source distribution (`sdist`).

## [0.1.0] - 2026-12-03

- Initial PyPI release (`ba1eefd541f4f1d36e0bf344c3fcc887327d50b5`): bidirectional OpenQASM 3 / Qiskit / Cirq <-> DeepMind Lean 4 transpiler and static extractor, sandboxed Linux `bwrap` kernel-replay verifier (`SANDBOXED_KERNEL_REPLAY` / `LOCAL_ELABORATION_AUDIT`), calibrated tail-risk demos (`qcert demo`), composite GitHub Action, badge generator, and GHCR/PyPI Trusted Publishing workflows.
