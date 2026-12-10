# Changelog

All notable changes to `qcert` are documented in this file.

## [0.2.1] - 2026-12-09

### Added
- `CITATION.cff` software citation metadata and Zenodo archival DOI release support.
- README CI, PyPI, Apache-2.0 license, and Python 3.11+ status badges.

## [0.2.0] - 2026-12-06

### Added
- `qcert.analysis.decision`: Exact rational tail-constrained candidate selection (`min E[C]` subject to `Pr(C > B) <= alpha`, tail-minimizing fallback when all candidates are certified infeasible, explicit disjoint mass-ledger accounting, `certificate_budget` binding on `CandidateEvaluation`, matched `input_trace` enforcement by default, and `UNRESOLVED` reporting for ambiguous or overlapping bounds).
- `qcert.analysis.tail_sim`: Exact rational (`Fraction`) evaluators for the Bocharov--Roetteler--Svore (`brs`) six-candidate fallback model, `13/16` magic-state distillation (`msd`) control-cost sweep, and finite/geometric Chernoff-MGF witness grid search (`optimal_over_checked_grid`) with conservative outward float rounding and lossless exact formatting past Python's decimal-digit string limit.
- `qcert decide` and `qcert compare` CLI subcommands (`qcert/cli.py`), enforcing strict top-level JSON schema and binding supplied tail certificates strictly to their declared budget.

### Fixed
- Validated nonnegative budgets across `qcert demo` (`equal-mean`, `correlated`, `rus`), validated positive `--cost-per-attempt` for `rus`, and rejected `--cost-per-attempt` when passed to non-`rus` demos (exit code 2).
- Replaced uncertified floating-point Chernoff overrides in `analyze_cost_distribution` and `geometric_rus_tail_report` with exact rational Chernoff witnesses and conservative outward float rounding, handling deterministic `success_prob=1` explicitly and avoiding overflow/underflow or Python decimal-digit conversion errors on large budgets (e.g., `budget=800` or `budget=2000`).
- Excluded historical internal artifacts and `dist_*` build outputs from the source distribution (`sdist`), and ensured shipped packaging tests run cleanly from an unpacked `sdist`.
- Bound `publish-pypi.yml` releases to an independently approved commit (`vars.QCERT_APPROVED_RELEASE_SHA`) and verified artifact SHA-256 digests across build and publish jobs.

## [0.1.0] - 2026-12-03

- Initial PyPI release (`ba1eefd541f4f1d36e0bf344c3fcc887327d50b5`): bidirectional OpenQASM 3 / Qiskit / Cirq <-> DeepMind Lean 4 transpiler and static extractor, sandboxed Linux `bwrap` kernel-replay verifier (`qcert verify --docker`, `SANDBOXED_KERNEL_REPLAY` / `LOCAL_ELABORATION_AUDIT`), calibrated tail-risk demos (`qcert demo`), composite GitHub Action, badge generator, and GHCR/PyPI Trusted Publishing workflows.
