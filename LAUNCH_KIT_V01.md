# qcert v0.1.0 launch drafts

## Show HN

**Show HN: qcert, a bridge from OpenQASM circuits to DeepMind's Lean library**

I built qcert to take a small circuit I already have and produce a Lean
module I can inspect and check. The Apache-2.0 Python core has zero runtime
dependencies. It takes supported OpenQASM 3 circuits, and optional Python
adapters let you import and export supported Qiskit and Cirq circuits. A
strict static extractor takes supported Lean circuits back to OpenQASM 3.
`qcert extract --discoveries` inspects supported discovery files at a pinned
DeepMind commit.

The verifier captures an immutable input snapshot and emits a receipt for
Lean v4.35.0. `qcert verify --docker` runs isolated Linux kernel replay
(`SANDBOXED_KERNEL_REPLAY`). The local option reports
`LOCAL_ELABORATION_AUDIT`, with `authoritative=false`.

The quickest thing to try is `qcert demo rus --budget 3 --cost-per-attempt 1`.
The model is a 5/8 success coin with one unit of cost per attempt. The
over-budget probability is exactly 27/512. The `equal-mean`, `correlated`,
and `rus` demos are calibration cases. Evaluation benchmarks are
pre-registered and held-out results remain unreported.

I'd like to hear where the supported circuit syntax gets in your way.

https://github.com/gouthamaenugu11/qcert

## r/QuantumComputing

**qcert v0.1.0 for trying small OpenQASM circuits in Lean**

If you have a small circuit in OpenQASM 3, qcert can generate a Lean module
for DeepMind's `formal-quantum-computation` library on Lean v4.35.0. The
Qiskit and Cirq adapters are optional, and the Apache-2.0 Python core has zero
runtime dependencies. For supported static Lean circuits, extraction
produces OpenQASM 3 and a resource audit. Discovery inspection reads from
a pinned upstream commit.

I included three exact rational tail-risk demos, `equal-mean`,
`correlated`, and `rus`. For RUS, each independent attempt is a 5/8
success coin. At unit cost per attempt and budget 3, exceeding the budget
means all three attempts failed, which has probability 27/512. These are
calibration examples. The evaluation benchmarks are pre-registered, with
held-out results still unreported.

The verifier checks an immutable source snapshot. Use
`qcert verify --docker` for the Linux `SANDBOXED_KERNEL_REPLAY` tier or
`qcert verify --mode local` for a `LOCAL_ELABORATION_AUDIT`.

If you try a small circuit, I'd be interested in which gates or control
constructs you need next.

https://github.com/gouthamaenugu11/qcert

## Lean Zulip (`#announce` or `#quantum`)

**qcert v0.1.0 for `formal-quantum-computation` on Lean v4.35.0**

I've put together an Apache-2.0 tool that lowers supported OpenQASM 3
circuits into modules for DeepMind's `formal-quantum-computation` library.
The Python core has zero runtime dependencies, with optional Qiskit and
Cirq adapters. The strict static extractor emits OpenQASM 3 from supported
`Circuit n` definitions and can inspect discovery files at a pinned commit.

The verifier uses an immutable input snapshot. A successful
`qcert verify --docker` run records `SANDBOXED_KERNEL_REPLAY` and
`authoritative=true` after Linux `bwrap` isolation and
`leanexport`/`leanchecker` replay. Local mode reports
`LOCAL_ELABORATION_AUDIT` with `authoritative=false`.

The `equal-mean`, `correlated`, and one-dimensional 5/8 RUS coin examples
are exact rational calibration cases. The evaluation benchmarks are
pre-registered and held-out results remain unreported.

Feedback on the declaration audit and replay receipt would be welcome.

https://github.com/gouthamaenugu11/qcert
