# `qcert` — OpenQASM 3 / Qiskit / Cirq ↔ Google DeepMind Lean 4 Bridge & Certifier

`qcert` is a lightweight, zero-dependency Python compiler, reverse extractor, tail-risk analyzer, and kernel-certificate verifier built for **[google-deepmind/formal-quantum-computation](https://github.com/google-deepmind/formal-quantum-computation)** (`arXiv:2611.09822`, Lean 4.35).

## Why `qcert`?
Google DeepMind open-sourced a landmark Lean 4 library for formally verifying quantum programs (`QuantumComputation`, `QuantumComputationSpecs`, and `discoveries`), yet 99% of quantum engineers write circuits in **OpenQASM 3, Qiskit, or Cirq**. `qcert` bridges that gap in both directions:

1. **Forward Compilation (`OpenQASM 3 / Qiskit / Cirq → DeepMind Lean 4`):** Automatically lowers Clifford+T circuits (including `sdg`, `tdg`, `cz`), mid-circuit measurements, classical `if/else` branches (`DynamicCircuit`), and `while` repeat-until-success loops (`QProg.qWhile`) into idiomatic Lean 4.35 modules with machine-checked `Circuit.count` / `DynamicCircuit.count` theorems.
2. **Reverse Extraction (`DeepMind Lean 4 → OpenQASM 3 + Resource Audit`):** Parses verified Lean `Circuit n` definitions back into runnable OpenQASM 3 with exact T-count, Toffoli-count, and spacetime volume $Q \cdot T$.
3. **Exact Tail-Risk & Chernoff-MGF Analysis (`qcert demo`):** Evaluates exact over-budget probability $\Pr(C > B)$ via rational arithmetic alongside optimal Chernoff–Cramér MGF bounds $\inf_{t>0} e^{-t(B+1)} \mathbb{E}[e^{t C}]$.
4. **Kernel Verification & Axiom Auditing (`qcert verify`):** Runs `lake env lean` against a pinned `formal-quantum-computation` checkout, audits `#print axioms` against the strict Comparator allowlist `["propext", "Quot.sound", "Classical.choice"]`, rejects `sorryAx`, and outputs a SHA-256 JSON verification certificate.

## 60-Second Quickstart

```bash
# Install in editable mode
uv pip install -e ".[dev]"

# 1. Inspect Paetznick-Svore 5/8 RUS tail risk vs Chernoff-MGF bound
qcert demo rus --budget 3 --cost-per-attempt 1

# 2. Compare equal-mean, equal-max adaptive circuits with opposite tail risk
qcert demo equal-mean --budget 10

# 3. Transpile an OpenQASM 3 dynamic circuit into DeepMind Lean 4
qcert transpile examples/adaptive_branch.qasm -o /tmp/AdaptiveBranch.lean

# 4. Machine-verify it with DeepMind's Lean 4.35 kernel + axiom audit
qcert verify /tmp/AdaptiveBranch.lean --repo ../formal-quantum-computation --cert /tmp/cert.json

# 5. Extract DeepMind's verified Bell circuit into OpenQASM 3
qcert extract ../formal-quantum-computation/QuantumComputation/Circuits/Examples/Bell.lean
```

## License
Apache-2.0
