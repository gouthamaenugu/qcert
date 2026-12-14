"""Comprehensive test suite for `qcert` (unit + live DeepMind Lean 4 kernel tests)."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest

from qcert import __version__
from qcert.analysis.tail_sim import (
    benchmark_correlated_bit,
    benchmark_equal_mean_circuits,
    geometric_rus_tail_report,
)
from qcert.backends.lean4 import emit_lean4
from qcert.cli import main as cli_main
from qcert.extractors.lean4_parser import extract_circuits_from_lean
from qcert.frontends.openqasm import emit_openqasm3, parse_openqasm
from qcert.verifier.runner import parse_axioms, verify_lean_file

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples"


def test_parse_static_openqasm_and_derived_expansion() -> None:
    src = (EXAMPLES_DIR / "bell_t.qasm").read_text(encoding="utf-8")
    ir = parse_openqasm(src, name="BellT")
    assert ir.num_qubits == 2
    assert ir.is_static_circuit
    summary = ir.summarize()
    # t (1 T) + tdg (Z·S·T = 1 T) -> 2 T gates total, 6 primitive gates total
    assert summary.t_count == 2
    assert summary.total_gates == 6
    assert summary.spacetime_volume_qt == 4

    lean_code = emit_lean4(ir, namespace="BellT")
    assert "def circuit : Circuit 2 :=" in lean_code
    assert "theorem t_count_eq : circuit.count PrimitiveGate.T = 2 := by" in lean_code
    assert "theorem size_eq : circuit.size = 6 := by" in lean_code


def test_parse_dynamic_branching_openqasm() -> None:
    src = (EXAMPLES_DIR / "adaptive_branch.qasm").read_text(encoding="utf-8")
    ir = parse_openqasm(src, name="AdaptiveBranch")
    assert ir.num_qubits == 3
    assert not ir.is_static_circuit
    assert not ir.has_loops
    summary = ir.summarize()
    assert summary.measurements == 2
    assert summary.branches == 2
    assert summary.t_count == 4

    lean_code = emit_lean4(ir, namespace="AdaptiveBranch")
    assert "def circuit : DynamicCircuit CVar 3 :=" in lean_code
    assert "DynamicCircuit.qIf" in lean_code
    assert "theorem worst_case_t_count : circuit.count PrimitiveGate.T = 4 := by" in lean_code


def test_parse_while_loop_openqasm() -> None:
    src = (EXAMPLES_DIR / "rus_loop.qasm").read_text(encoding="utf-8")
    ir = parse_openqasm(src, name="RUSLoop")
    assert ir.has_loops
    summary = ir.summarize()
    assert summary.loops == 1
    assert summary.t_count == 2

    lean_code = emit_lean4(ir, namespace="RUSLoop")
    assert "QProg.qWhile" in lean_code
    assert "noncomputable def prog : QProg CVar (2 ^ 2) :=" in lean_code


def test_reverse_extract_deepmind_bell(fqc_repo: Path) -> None:
    bell_lean = fqc_repo / "QuantumComputation/Circuits/Examples/Bell.lean"
    circuits = extract_circuits_from_lean(bell_lean.read_text(encoding="utf-8"))
    assert len(circuits) == 1
    c = circuits[0]
    assert c.name == "circuit"
    assert c.num_qubits == 2
    assert c.summarize().gate_counts == {"H": 1, "CNOT": 1}

    qasm = emit_openqasm3(c)
    assert "OPENQASM 3.0;" in qasm
    assert "h q[0];" in qasm
    assert "cx q[0], q[1];" in qasm

    # Round-trip back to IR
    rt = parse_openqasm(qasm, name="BellRT")
    assert rt.summarize().gate_counts == {"H": 1, "CNOT": 1}


def test_tail_risk_calibration_benchmarks() -> None:
    ra, rb = benchmark_equal_mean_circuits(budget=10)
    assert ra.expected_cost == Fraction(8)
    assert rb.expected_cost == Fraction(8)
    assert ra.max_cost == 12
    assert rb.max_cost == 12
    assert ra.exact_exceed_prob == Fraction(1, 2)
    assert rb.exact_exceed_prob == Fraction(1, 4)
    # Chernoff MGF bound must always upper-bound exact tail probability
    assert ra.chernoff_mgf_bound >= float(ra.exact_exceed_prob) - 1e-12
    assert rb.chernoff_mgf_bound >= float(rb.exact_exceed_prob) - 1e-12
    assert rb.chernoff_mgf_bound <= rb.markov_bound + 1e-9

    # Boundary check: at budget = 12, exceedance is strictly 0
    ra12, rb12 = benchmark_equal_mean_circuits(budget=12)
    assert ra12.exact_exceed_prob == Fraction(0)
    assert rb12.exact_exceed_prob == Fraction(0)

    # Correlated bit reuse: must be 1/2, NOT 1/4
    rc = benchmark_correlated_bit(budget=1)
    assert rc.exact_exceed_prob == Fraction(1, 2)

    # Paetznick-Svore 5/8 RUS: >3 attempts = (3/8)^3 = 27/512
    rus3 = geometric_rus_tail_report("RUS", Fraction(5, 8), cost_per_attempt=1, budget=3)
    assert rus3["exact_exceed_prob"] == "27/512"
    assert float(rus3["chernoff_mgf_bound"]) >= 27 / 512 - 1e-12  # type: ignore[arg-type]

    rus5 = geometric_rus_tail_report("RUS", Fraction(5, 8), cost_per_attempt=1, budget=5)
    assert rus5["exact_exceed_prob"] == "243/32768"


def test_parse_axioms_helper() -> None:
    sample = (
        "'BellT.t_count_eq' does not depend on any axioms\n"
        "'TailBounds.chernoff' depends on axioms: [propext, Classical.choice, Quot.sound]\n"
    )
    parsed = parse_axioms(sample)
    assert parsed["BellT.t_count_eq"] == []
    assert set(parsed["TailBounds.chernoff"]) == {"propext", "Classical.choice", "Quot.sound"}


def test_cli_transpile_missing_input_returns_2(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["transpile", "missing.qasm"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "Could not read missing.qasm" in captured.err
    assert "Traceback" not in captured.err


def test_cli_extract_missing_input_returns_2(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["extract", "missing.lean"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "Could not read missing.lean" in captured.err
    assert "Traceback" not in captured.err


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["--version"])
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.strip() == f"qcert {__version__}"


def test_cli_demo_smoke(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["demo", "rus", "--budget", "3", "--cost-per-attempt", "1"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["exact_exceed_prob"] == "27/512"


def test_live_lean4_kernel_verification_static_and_dynamic(tmp_path: Path, fqc_repo: Path) -> None:
    """End-to-end test: transpile OpenQASM 3 -> Lean 4 and verify in DeepMind's real Lean 4.35 kernel."""
    for qasm_name, ns in [("bell_t.qasm", "BellT"), ("adaptive_branch.qasm", "AdaptiveBranch")]:
        src = (EXAMPLES_DIR / qasm_name).read_text(encoding="utf-8")
        ir = parse_openqasm(src, name=ns)
        lean_path = tmp_path / f"{ns}.lean"
        lean_path.write_text(emit_lean4(ir, namespace=ns), encoding="utf-8")

        cert = verify_lean_file(lean_path, fqc_repo)
        assert cert.status == "VERIFIED", f"Lean verification failed:\n{cert.stdout}\n{cert.stderr}"
        assert cert.disallowed_axioms == []
        assert len(cert.theorem_axioms) >= 2
