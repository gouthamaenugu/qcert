"""Exact extraction and provenance controls against the real DeepMind sources."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from qcert.backends.lean4 import emit_lean4
from qcert.extractors.lean4_parser import (
    UnsupportedCircuitSyntaxError,
    extract_circuits_from_lean,
    format_discovery_report_json,
    inspect_deepmind_discoveries,
    inspect_discovery_blob,
)
from qcert.frontends.openqasm import emit_openqasm3, parse_openqasm
from qcert.ir import GateOp

PIN = "a88de8ff65d78af564b2373088ca369dc95f6547"
ARCSIN = "QuantumComputationDiscoveries/Primitives/Arcsin.lean"
GROVER = "QuantumComputationDiscoveries/Algorithms/GroverFindAny.lean"


@pytest.fixture(scope="module")
def deepmind_repo() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "formal-quantum-computation"
        if candidate.is_dir():
            return candidate
    pytest.fail("The formal-quantum-computation reference checkout was not found")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


def test_bell_exact_openqasm3_round_trip(deepmind_repo: Path) -> None:
    source = (
        deepmind_repo / "QuantumComputation/Circuits/Examples/Bell.lean"
    ).read_text(encoding="utf-8")
    (circuit,) = extract_circuits_from_lean(source)
    expected = (GateOp("H", (0,)), GateOp("CNOT", (0, 1)))
    assert circuit.name == "circuit"
    assert circuit.num_qubits == 2
    assert circuit.ops == expected
    qasm = emit_openqasm3(circuit)
    assert qasm == (
        'OPENQASM 3.0;\ninclude "stdgates.inc";\nqubit[2] q;\nh q[0];\ncx q[0], q[1];\n'
    )
    round_trip = parse_openqasm(qasm, name=circuit.name)
    assert round_trip.num_qubits == 2
    assert round_trip.ops == expected
    assert emit_openqasm3(round_trip) == qasm


def test_sequence_nested_expressions_proofs_and_comments() -> None:
    source = """
/- Defs in comments are ignored.
   /- def ignored : Circuit 3 := unknownHelper 0 -/ -/
@[expose]
noncomputable def nested : Circuit 3 :=
  Circuit.sequence [
    (Circuit.X 0 ;;c (Y 1 ;;ᶜ Z 2)),
    -- Circuit.T 0, unknownHelper 1
    Circuit.sequence [H 0, S 1, Circuit.T 2],
    TOFF 0 /- middle /- nested -/ comment -/ 1 2 (by decide),
    SWAP 2 1 (by have h : (2 : Nat) ≠ 1 := by decide; omega),
    CNOT 1 0,
  ]
-- def ignoredAgain : Circuit 3 := unknownHelper 1
def empty : Circuit 3 := Circuit.sequence []
theorem unrelated : True := by trivial
"""
    nested, empty = extract_circuits_from_lean(source)
    assert nested.name == "nested"
    assert nested.num_qubits == 3
    assert nested.ops == (
        GateOp("X", (0,)),
        GateOp("Y", (1,)),
        GateOp("Z", (2,)),
        GateOp("H", (0,)),
        GateOp("S", (1,)),
        GateOp("T", (2,)),
        GateOp("TOFF", (0, 1, 2)),
        GateOp("SWAP", (2, 1)),
        GateOp("CNOT", (1, 0)),
    )
    assert empty.ops == ()


def test_extracts_all_three_toffoli_proofs_from_qcert_emitter() -> None:
    ir = parse_openqasm("OPENQASM 3.0; qubit[3] q; ccx q[0], q[1], q[2];")
    (circuit,) = extract_circuits_from_lean(emit_lean4(ir))
    assert circuit.num_qubits == ir.num_qubits
    assert circuit.ops == ir.ops


def test_unsupported_composition_fails_whole_extraction() -> None:
    source = """
def valid : Circuit 2 := Circuit.H 0
def invalid : Circuit 2 := Circuit.H 0 ;;ᶜ unknownHelper 1
"""
    with pytest.raises(UnsupportedCircuitSyntaxError, match="invalid.*unknownHelper"):
        extract_circuits_from_lean(source)


@pytest.mark.parametrize(
    "body",
    [
        "Circuit.H 0 unknownHelper 1",
        "Circuit.H 0\n  /-- comment -/\n  unknownHelper 1",
        "Circuit.H 0\n  simp only []",
        "Circuit.H 0\n#unknownHelper 1",
        "Circuit.H 0 ;;c DynamicCircuit.measure 1",
        "Circuit.sequence [Circuit.H 0, unknownHelper 1]",
        "CNOT 0",
        "CNOT 0 1 (unknownHelper 1)",
        "CNOT 0 1 (by",
        "CNOT 0 1 (by decide) (by decide)",
        "Circuit.H 0 1",
        "H 2",
        "CNOT 0 0 (by decide)",
        "(Circuit.H 0",
        "Circuit.H 0 /- unclosed",
        "(" * 129 + "H 0" + ")" * 129,
    ],
)
def test_rejects_unconsumed_or_malformed_syntax(body: str) -> None:
    with pytest.raises(UnsupportedCircuitSyntaxError):
        extract_circuits_from_lean(f"def invalid : Circuit 2 := {body}")


def test_inspects_pinned_discovery_blobs_without_checkout_changes(
    deepmind_repo: Path,
) -> None:
    before = _git(deepmind_repo, "status", "--porcelain")
    try:
        arcsin, grover = inspect_deepmind_discoveries(deepmind_repo, PIN[:12])
        assert arcsin == inspect_discovery_blob(deepmind_repo, ARCSIN)
        assert grover == inspect_discovery_blob(deepmind_repo, GROVER)
        for report, path in ((arcsin, ARCSIN), (grover, GROVER)):
            assert report.commit_sha == PIN
            assert report.blob_path == path
            assert report.provenance == "source-inspected"
            assert report.exact_gate_list is None
            data = json.loads(format_discovery_report_json(report))
            assert data["commit_sha"] == PIN
            assert data["provenance"] == "source-inspected"
            assert data["exact_gate_list"] is None
            lines = _git(deepmind_repo, "show", f"{PIN}:{path}").splitlines()
            for metric in report.metrics:
                assert metric.evidence_lines
                assert all(1 <= index <= len(lines) for index in metric.evidence_lines)

        assert {"ArcsinPrec.k25", "arcsinAncillas", "arcsin_k25_const_cost"} <= set(
            arcsin.declarations
        )
        assert arcsin.parameters["k"] == 25
        assert arcsin.parameters["arcsinAncillas"] == 50
        metrics = {metric.name: metric for metric in arcsin.metrics}
        assert {
            name: (m.value, m.units, m.relation) for name, m in metrics.items()
        } == {
            "arcsinAncillas": (50, "qubits", "="),
            "logical_qubits": (100, "qubits", "="),
            "TOFF": (0, "gates", "="),
            "T": (3698, "gates", "<="),
            "Q*T": (369800, "qubit*T-gates", "<="),
        }
        assert 490 in metrics["arcsinAncillas"].evidence_lines
        assert {56, 460, 490} <= set(metrics["logical_qubits"].evidence_lines)
        assert 476 in metrics["TOFF"].evidence_lines
        assert {501, 502} <= set(metrics["T"].evidence_lines)
        assert {477, 480, 483} <= set(metrics["Q*T"].evidence_lines)

        assert {
            "groverFindAnyProgram",
            "groverFindAny_rel_cost",
            "vanillaFindAnyCost",
        } <= set(grover.declarations)
        assert grover.hypotheses == (
            "groverFindAnyCells m k = true",
            "n ≥ n₀",
            "k ≤ 2 ^ n",
        )
        assert (
            grover.parameters["vanillaFindAnyCost"]
            == "(π / 4) * √((2 ^ n : ℝ) / (m * k))"
        )
        (rounds,) = grover.metrics
        assert rounds.name == "expected_parallel_oracle_rounds"
        assert rounds.value == "groverFindAnyRelCost m k * vanillaFindAnyCost n m k"
        assert rounds.units == "parallel oracle rounds"
        assert rounds.relation == "asymptotic_le"
        assert {102, 112, 175, 176, 178, 180} <= set(rounds.evidence_lines)
    finally:
        assert _git(deepmind_repo, "status", "--porcelain") == before
