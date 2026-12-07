## qcert v0.2.0 (2026-12-06)

### Highlights
- **Exact Tail-Constrained Candidate Selection (`qcert decide` & `qcert.analysis.decision`):** Selects the minimum expected-cost candidate satisfying $\Pr(C > B) \le \alpha$ using exact `Fraction` arithmetic, with tail-minimizing fallback when all candidates are certified infeasible, explicit disjoint mass-ledger accounting, `certificate_budget` binding in both the Python API and CLI, matched `input_trace` validation by default (`--allow-unmatched-input-trace` opt-in), strict input schema validation, and `UNRESOLVED` diagnostics for ambiguous or overlapping intervals.
- **Reference Model Evaluators (`qcert compare`):** Evaluates the Bocharov--Roetteler--Svore (`brs`) six-candidate fallback cost model and the `13/16` magic-state distillation (`msd`) control-cost sweep using exact rational Chernoff-MGF witness grids (`finite_513`, `geometric_512`, `optimal_over_checked_grid`).
- **Soundness, Packaging & Release-Gate Hardening:**
  - `analyze_cost_distribution` and `geometric_rus_tail_report` now report exact rational Chernoff-MGF witnesses with conservative outward float rounding and lossless exact formatting past Python's decimal-digit string limit, eliminating overflow/underflow on large budgets (e.g., `--budget 800`, `--budget 2000`) and handling deterministic `success_prob=1` explicitly.
  - `qcert demo` validates nonnegative budgets across all demos, validates positive `--cost-per-attempt` on `rus`, and rejects `--cost-per-attempt` on non-`rus` demos (exit code 2).
  - Clean `sdist` packaging excluding historical internal files and `dist_*` build outputs, verified by running `pytest` on the unpacked `sdist`.
  - Release publication workflow (`publish-pypi.yml`) verifies `vars.QCERT_APPROVED_RELEASE_SHA` and built distribution SHA-256 digests before Trusted Publishing upload.
