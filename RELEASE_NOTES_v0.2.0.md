## qcert v0.2.0 (2026-12-06)

### Highlights
- **Exact Tail-Constrained Candidate Selection (`qcert decide`):** Selects the minimum expected-cost candidate satisfying $\Pr(C > B) \le \alpha$ using exact `Fraction` arithmetic, with tail-minimizing fallback when all candidates are certified infeasible, explicit disjoint mass-ledger accounting, matched `input_trace` validation by default (`--allow-unmatched-input-trace` opt-in), strict input schema / certificate-budget binding, and `UNRESOLVED` diagnostics for ambiguous or overlapping intervals.
- **Reference Model Evaluators (`qcert compare`):** Evaluates the Bocharov--Roetteler--Svore (`brs`) six-candidate fallback cost model and the `13/16` magic-state distillation (`msd`) control-cost sweep using exact rational Chernoff-MGF witness grids (`finite_513`, `geometric_512`).
- **Soundness & Input Validation Fixes:**
  - `qcert demo rus` now derives its Chernoff-MGF bound from exact rational arithmetic with conservative outward float rounding (`chernoff_mgf_bound_exact` + `chernoff_mgf_bound`), eliminating floating-point underflow to `0.0` on large budgets (e.g. `--budget 800`).
  - `qcert demo` validates nonnegative budgets and positive attempt costs cleanly (exit code 2 on invalid inputs).
  - Clean `sdist` packaging excluding historical internal files.
