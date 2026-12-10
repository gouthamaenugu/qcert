# qcert

[![CI](https://github.com/gouthamaenugu/qcert/actions/workflows/ci.yml/badge.svg)](https://github.com/gouthamaenugu/qcert/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/qcert.svg)](https://pypi.org/project/qcert/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![DOI](https://zenodo.org/badge/github/1482931377.svg)](https://doi.org/10.5281/zenodo.25037759)

qcert converts supported OpenQASM 3 circuits to Lean 4 modules for
[Google DeepMind's formal-quantum-computation library](https://github.com/google-deepmind/formal-quantum-computation)
and extracts supported static Lean `Circuit n` definitions back to OpenQASM 3.
The Python core has no runtime dependencies. The optional `qcert[qiskit]`
and `qcert[cirq]` extras enable Python adapters for supported circuits in
those frameworks.

## 60-second quickstart

From an empty working directory, with Python 3.11+ and uv installed:

```bash
uv venv
source .venv/bin/activate
uv pip install qcert

qcert demo rus --budget 3 --cost-per-attempt 1
qcert demo equal-mean --budget 10
qcert demo correlated --budget 1

cat > bell.qasm <<'QASM'
OPENQASM 3.0;
include "stdgates.inc";
qubit[2] q;
h q[0];
cx q[0], q[1];
QASM

qcert transpile bell.qasm -o Bell.lean --namespace Bell
qcert extract Bell.lean --json
```

The demos report exact rational probabilities for their calibration models.
With unit attempt cost and success probability 5/8, the RUS demo reports an
over-budget probability of 27/512 at budget 3. Extraction is static and
limited to the supported circuit syntax. Its JSON includes the emitted
OpenQASM 3 and resource counts.

## Tail-risk comparison and candidate selection

`qcert compare` evaluates the Bocharov--Roetteler--Svore (`brs`) six-candidate
fallback cost model and the `13/16` magic-state distillation (`msd`) control-cost
sweep using exact rational arithmetic. `qcert decide` selects the lowest
expected-cost candidate whose tail exceedance satisfies $\Pr(C > B) \le \alpha$
(falling back to the smallest certified tail upper bound when all candidates are
certified infeasible, with explicit mass-ledger accounting and `UNRESOLVED` for
ambiguous or overlapping bounds). All compared candidates must share matching
`input_trace` (unless `--allow-unmatched-input-trace` is explicitly passed),
and the caller is responsible for ensuring compared candidates evaluate the
same initial state and cost model. Externally supplied `expected_cost`/`tail_prob`
fields are caller assertions unless backed by verified Lean proof provenance:

```bash
qcert compare --family brs --budget 10 --alpha 0.05
qcert compare --family msd --budget 16 --alpha 0.10

cat > candidates.json <<'JSON'
{
  "candidates": [
    {"candidate_id": "det", "distribution": {"10": "1"}, "input_trace": "1"},
    {"candidate_id": "prob", "distribution": {"6": "3/4", "18": "1/4"}, "input_trace": "1"}
  ]
}
JSON

# Selects "det" (tail 0 <= 0.05; "prob" has tail 1/4 > 0.05):
qcert decide --input candidates.json --budget 10 --alpha 0.05
qcert decide --input candidates.json --budget 10 --alpha 0.05 --sweep
```

## Inspect discoveries and verify with Lean

Use a checkout of DeepMind's library containing the pinned revision below.
The verifier uses Lean `v4.35.0`. To build that reference checkout, run the
following with [elan](https://github.com/leanprover/elan) installed on your PATH:

```bash
git clone https://github.com/google-deepmind/formal-quantum-computation.git
FQC_REPO="$PWD/formal-quantum-computation"
git -C "$FQC_REPO" checkout a88de8ff65d78af564b2373088ca369dc95f6547
(
  cd "$FQC_REPO"
  elan toolchain install "$(cat lean-toolchain)"
  lake exe cache get
  lake build QuantumComputation
)

qcert extract --discoveries --repo "$FQC_REPO"
qcert verify --mode local Bell.lean --repo "$FQC_REPO" --cert bell-local.json
```

Discovery inspection reads supported files from the pinned Git commit.
Verification works from a private snapshot of the input and records its
hash in the JSON receipt. A successful receipt identifies its trust tier:

| Trust tier | `authoritative` | What ran |
| --- | --- | --- |
| `SANDBOXED_KERNEL_REPLAY` | `true` | Linux `bwrap` isolation and kernel replay of exported declarations using `leanexport` and `leanchecker`. |
| `LOCAL_ELABORATION_AUDIT` | `false` | Local Lean elaboration and axiom audit. |

For sandboxed replay through Docker, pull the image before the first run:

```bash
docker pull ghcr.io/gouthamaenugu/qcert-bwrap-lean435:v4.35.0
```

You can also build the image from the root of a qcert source checkout:

```bash
docker build -f docker/Dockerfile.bwrap-lean435 -t qcert-bwrap-lean435:v4.35.0 docker
```

From the directory containing `Bell.lean`, use the built Lean checkout with
a Docker engine that supports the verifier's Linux sandbox preflight:

```bash
qcert verify --docker Bell.lean --repo "$FQC_REPO" --cert bell-replay.json
```

## GitHub Action and badge

In a workflow in the qcert checkout, put these steps in a Linux job. First
generate and commit `Bell.lean` (from the quickstart `qcert transpile bell.qasm
-o Bell.lean --namespace Bell` step) into the repository root so the workflow
can verify it. The composite action verifies the file, writes a job summary, and
generates an SVG badge from the receipt.

```yaml
- uses: actions/checkout@v4
- uses: ./.github/actions/qcert-action
  with:
    lean-file: Bell.lean
    require-sandbox: "true"
    cert-out: bell-replay.json
    badge-out: qcert-badge.svg
- uses: actions/upload-artifact@v4
  if: always()
  with:
    name: qcert-verification
    path: |
      bell-replay.json
      qcert-badge.svg
```

After copying the generated SVG to your README's directory, embed it with
`![qcert verification status](qcert-badge.svg)`. The green badge requires a
successful authoritative receipt. A successful local audit has an amber badge.

## License

[Apache-2.0](LICENSE)
