# qcert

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
qcert demo correlated --budget 10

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

## Tail-risk comparison and preregistered decision rule

`qcert compare` evaluates the Bocharov--Roetteler--Svore (`brs`) and
magic-state distillation (`msd`) reference cost models using exact rational
arithmetic, and `qcert decide` applies the preregistered tail-constrained
decision rule (minimizing expected cost subject to certified
$\Pr(C > B) \le \alpha$, with certified-infeasible fallback and explicit
mass-ledger accounting) to a candidate JSON file:

```bash
qcert compare --family brs --budget 10 --alpha 0.05
qcert compare --family msd --budget 16 --alpha 0.10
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

In a workflow in the qcert checkout, put these steps in a Linux job. The
example uses the quickstart's `Bell.lean` checked into the repository.
The composite action verifies the file, writes a job summary, and generates
an SVG badge from the receipt.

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
