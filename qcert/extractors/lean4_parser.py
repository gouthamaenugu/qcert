"""Reverse extractor: parses Google DeepMind `formal-quantum-computation` Lean 4
`Circuit n` definitions back into `QuantumProgramIR` -> OpenQASM 3 + Resource Audit.

Supports standard `Circuit` idioms in DeepMind's repo:
- `Circuit.H 0 ;;ᶜ Circuit.CNOT 0 1 (by decide)`
- `Circuit.sequence [Circuit.T 0, Circuit.TOFF 0 1 2 ...]`
- `Circuit.X`, `Y`, `Z`, `H`, `S`, `T`, `CNOT`, `SWAP`, `TOFF`
"""

from __future__ import annotations

import re

from qcert.ir import GateOp, QuantumProgramIR

_DEF_RE = re.compile(
    r"def\s+(?P<name>[A-Za-z0-9_']+)\s*:\s*Circuit\s+(?P<n>\d+)\s*:=\s*(?P<body>[\s\S]*?)(?=\n\s*(?:/--|def\s|theorem\s|lemma\s|end\s|#print|\Z))"
)

_GATE_RE = re.compile(
    r"(?:Circuit\.)?(?P<gate>TOFF|CNOT|SWAP|X|Y|Z|H|S|T)\s+"
    r"(?P<w0>\d+)(?:\s+(?P<w1>\d+)(?:\s+(?P<w2>\d+))?)?"
)


def extract_circuits_from_lean(source: str) -> list[QuantumProgramIR]:
    """Extract all top-level `def <name> : Circuit <n> := ...` definitions from Lean 4 source."""
    results: list[QuantumProgramIR] = []
    for match in _DEF_RE.finditer(source):
        name = match.group("name")
        num_qubits = int(match.group("n"))
        body = match.group("body")

        ops: list[GateOp] = []
        for gm in _GATE_RE.finditer(body):
            gate = gm.group("gate")
            if gate in ("X", "Y", "Z", "H", "S", "T"):
                wires = (int(gm.group("w0")),)
            elif gate in ("CNOT", "SWAP"):
                if gm.group("w1") is None:
                    continue
                wires = (int(gm.group("w0")), int(gm.group("w1")))
            elif gate == "TOFF":
                if gm.group("w1") is None or gm.group("w2") is None:
                    continue
                wires = (int(gm.group("w0")), int(gm.group("w1")), int(gm.group("w2")))
            else:
                continue
            ops.append(GateOp(gate=gate, wires=wires))  # type: ignore[arg-type]

        results.append(
            QuantumProgramIR(
                name=name,
                num_qubits=num_qubits,
                ops=tuple(ops),
                source_format="lean4-deepmind",
            )
        )
    return results
