"""Native SDK round-trips and live Lean verification."""

import subprocess
from pathlib import Path

import cirq
import numpy as np
import pytest
from qiskit import QuantumCircuit, qasm3
from qiskit.circuit import Clbit, IfElseOp
from qiskit.circuit.classical import expr
from qiskit.providers.basic_provider import BasicSimulator
from sympy import Eq, Symbol

from qcert.backends.lean4 import emit_lean4
from qcert.frontends.adapters import from_cirq, from_qiskit, to_cirq, to_qiskit
from qcert.frontends.openqasm import emit_openqasm3, parse_openqasm
from qcert.ir import ClassicalCondition, GateOp, IfBranchOp, MeasureOp, QuantumProgramIR, ResetOp

DEEPMIND_REPO = next(
    parent / "formal-quantum-computation"
    for parent in Path(__file__).resolve().parents
    if (parent / "formal-quantum-computation" / "lean-toolchain").is_file()
)


@pytest.mark.parametrize("ghz", [False, True], ids=["bell", "ghz_t"])
def test_ordered_native_round_trip(ghz: bool) -> None:
    n = 3 if ghz else 2
    qiskit_circuit = QuantumCircuit(n, name="Entangled")
    qubits = cirq.LineQubit.range(n)
    cirq_circuit = cirq.Circuit(cirq.H(qubits[0]), cirq.CNOT(*qubits[:2]))
    qiskit_circuit.h(0)
    qiskit_circuit.cx(0, 1)
    expected = (GateOp("H", (0,)), GateOp("CNOT", (0, 1)))
    if ghz:
        qiskit_circuit.cx(1, 2)
        qiskit_circuit.t(2)
        cirq_circuit.append([cirq.CNOT(*qubits[1:]), cirq.T(qubits[2])])
        expected += (GateOp("CNOT", (1, 2)), GateOp("T", (2,)))

    qiskit_ir = from_qiskit(qiskit_circuit)
    cirq_ir = from_cirq(cirq_circuit)
    assert qiskit_ir.ops == cirq_ir.ops == expected
    assert qiskit_ir.name == "Entangled"

    native_qiskit = to_qiskit(qiskit_ir)
    assert native_qiskit == qiskit_circuit
    assert from_qiskit(native_qiskit).ops == expected
    native_cirq = to_cirq(cirq_ir)
    assert list(native_cirq.all_operations()) == list(cirq_circuit.all_operations())
    assert from_cirq(native_cirq).ops == expected


def test_clifford_t_derived_gate_round_trip() -> None:
    qc = QuantumCircuit(3)
    qc.y(0)
    qc.z(1)
    qc.s(2)
    qc.sdg(0)
    qc.tdg(1)
    qc.cz(2, 0)
    qc.swap(2, 1)
    qc.ccx(2, 1, 0)
    a, b, c = cirq.LineQubit.range(3)
    cc = cirq.Circuit.from_moments(
        cirq.Y(a),
        cirq.Z(b),
        cirq.S(c),
        (cirq.S**-1)(a),
        (cirq.T**-1)(b),
        cirq.CZ(c, a),
        cirq.SWAP(c, b),
        cirq.CCX(c, b, a),
    )
    qiskit_ir = from_qiskit(qc)
    cirq_ir = from_cirq(cc)
    assert qiskit_ir.ops == cirq_ir.ops
    assert from_qiskit(to_qiskit(qiskit_ir)).ops == qiskit_ir.ops
    assert from_cirq(to_cirq(cirq_ir)).ops == cirq_ir.ops
    np.testing.assert_allclose(to_cirq(cirq_ir).unitary(), cc.unitary(), atol=1e-12)


@pytest.mark.parametrize("outcome", [0, 1])
def test_qiskit_if_test_with_else(outcome: int) -> None:
    qiskit_circuit = QuantumCircuit(3, 2)
    if outcome:
        qiskit_circuit.x(2)
    qiskit_circuit.measure(2, 1)
    with qiskit_circuit.if_test((qiskit_circuit.clbits[1], False)) as otherwise:
        qiskit_circuit.x(0)
    with otherwise:
        qiskit_circuit.x(1)
    qiskit_circuit.measure(0, 0)

    ir = from_qiskit(qiskit_circuit)
    branch = IfBranchOp(
        ClassicalCondition("c_1", "==", 0),
        (GateOp("X", (0,)),),
        (GateOp("X", (1,)),),
    )
    assert ir.ops[-3:] == (MeasureOp(2, "c_1"), branch, MeasureOp(0, "c_0"))
    native_qiskit = to_qiskit(ir)
    assert isinstance(native_qiskit.data[-2].operation, IfElseOp)
    assert from_qiskit(native_qiskit).ops == ir.ops
    assert parse_openqasm(qasm3.dumps(qiskit_circuit)).ops == ir.ops

    # The offline Qiskit BasicSimulator supports reset but does not execute IfElseOp.
    # Simulate the native Cirq lowering of the round-tripped Qiskit program.
    result = cirq.Simulator().run(to_cirq(from_qiskit(native_qiskit)), repetitions=8)
    assert result.histogram(key="c_1") == {outcome: 8}
    assert result.histogram(key="c_0") == {1 - outcome: 8}


def test_qiskit_expression_and_reordered_branch_resources() -> None:
    qc = QuantumCircuit(3, 2)
    qv, cv = qc.clbits
    inner = QuantumCircuit(2)
    local_bits = [Clbit(), Clbit()]
    inner.add_bits(local_bits)
    inner.measure(1, local_bits[0])
    inner.x(0)
    qc.if_test(expr.logic_not(cv), inner, [qc.qubits[2], qc.qubits[0]], [qv, cv])
    ir = from_qiskit(qc)
    assert ir.ops == (
        IfBranchOp(ClassicalCondition("c_1", "==", 0), (MeasureOp(0, "c_0"), GateOp("X", (2,)))),
    )
    assert from_qiskit(to_qiskit(ir)).ops == ir.ops


def test_qiskit_bit_comparison_expression() -> None:
    qc = QuantumCircuit(2, 2)
    with qc.if_test(expr.not_equal(qc.clbits[0], True)):
        qc.y(1)
    assert from_qiskit(qc).ops == (
        IfBranchOp(ClassicalCondition("c_0", "==", 0), (GateOp("Y", (1,)),)),
    )


@pytest.mark.parametrize("outcome", [0, 1])
def test_cirq_dynamic_control(outcome: int) -> None:
    control, target = cirq.LineQubit.range(2)
    circuit = cirq.Circuit()
    if outcome:
        circuit.append(cirq.X(control))
    circuit.append(cirq.measure(control, key="flag"))
    circuit.append(cirq.X(target).with_classical_controls("flag"))
    circuit.append(cirq.measure(target, key="result"))
    ir = from_cirq(circuit)
    assert ir.ops[-2:] == (
        IfBranchOp(ClassicalCondition("flag", "==", 1), (GateOp("X", (1,)),)),
        MeasureOp(1, "result"),
    )
    native_cirq = to_cirq(ir)
    assert from_cirq(native_cirq).ops == ir.ops
    for executable in (circuit, native_cirq):
        result = cirq.Simulator().run(executable, repetitions=8)
        assert result.histogram(key="flag") == result.histogram(key="result") == {outcome: 8}


def test_cirq_idle_wires_are_preserved() -> None:
    ir = QuantumProgramIR("IdleWires", 4, ops=(GateOp("X", (2,)),))
    round_tripped = from_cirq(to_cirq(ir))
    assert round_tripped.num_qubits == ir.num_qubits
    assert round_tripped.ops == ir.ops


def test_local_reset_preserves_spectator_and_compiles_in_lean(tmp_path: Path) -> None:
    ir = parse_openqasm(
        "OPENQASM 3.0; qubit[2] q; bit c_reset_scratch; x q[1]; x q[0]; reset q[0];",
        name="LocalReset",
    )
    assert ir.ops == (GateOp("X", (1,)), GateOp("X", (0,)), ResetOp(0))

    qc = to_qiskit(ir)
    assert from_qiskit(qc).ops == ir.ops
    assert parse_openqasm(qasm3.dumps(qc)).ops == ir.ops
    qc.measure_all()
    assert BasicSimulator().run(qc, shots=8).result().get_counts() == {"10 0": 8}

    cc = to_cirq(ir)
    assert from_cirq(cc).ops == ir.ops
    density = cirq.DensityMatrixSimulator().simulate(cc).final_density_matrix
    # Cirq orders |q0 q1⟩, so the expected state is |01⟩.
    np.testing.assert_allclose(density, np.diag([0, 1, 0, 0]), atol=1e-7)

    lean_code = emit_lean4(ir)
    assert "QProg.qSet" not in lean_code
    assert "QProg.resetRegister CVar.c_reset_scratch_ (QRegister.singleton (n := 2) 0)" in lean_code
    lean_file = tmp_path / "LocalReset.lean"
    lean_file.write_text(
        lean_code
        + """
open QProg
open scoped QProg.Notation
example : LocalReset.prog =
    (Circuit.sequence [Circuit.X 1, Circuit.X 0] : Circuit 2).compile ;;
    QProg.qMeasure LocalReset.CVar.c_reset_scratch_
      (QRegister.singleton (n := 2) 0).resetMeasurement.toMeasurement ;;
    QProg.assign LocalReset.CVar.c_reset_scratch_ 0 := rfl
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["lake", "env", "lean", str(lean_file)],
        cwd=DEEPMIND_REPO,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_openqasm_positive_bit_predicate_and_register_local_reset() -> None:
    program = """
        OPENQASM 3.0;
        qubit[2] a;
        qubit[2] b;
        bit[2] c;
        c[1] = measure b[0];
        if (c[1]) { reset b; }
    """
    ir = parse_openqasm(program)
    assert ir.ops == (
        MeasureOp(2, "c_1"),
        IfBranchOp(ClassicalCondition("c_1", "==", 1), (ResetOp(2), ResetOp(3))),
    )
    assert parse_openqasm(emit_openqasm3(ir)).ops == ir.ops


@pytest.mark.parametrize(
    "op",
    [
        GateOp("X", (2,)),
        MeasureOp(-1, "bit0"),
        ResetOp(2),
        IfBranchOp(ClassicalCondition("bit0", "==", 1), (), (ResetOp(-1),)),
    ],
)
def test_wire_validation(op: GateOp | MeasureOp | ResetOp | IfBranchOp) -> None:
    with pytest.raises(ValueError, match="out of range"):
        QuantumProgramIR("InvalidWire", 2, ("bit0",), (op,))


def test_classical_declarations_and_distinct_wires() -> None:
    with pytest.raises(ValueError, match="Duplicate classical variable"):
        QuantumProgramIR("DuplicateClassical", 2, ("flag", "flag"))
    with pytest.raises(ValueError, match="Invalid classical variable"):
        QuantumProgramIR("InvalidClassical", 2, ("1flag",))
    with pytest.raises(ValueError, match="Unknown classical variable"):
        QuantumProgramIR("MissingClassical", 2, ops=(MeasureOp(0, "missing"),))
    with pytest.raises(ValueError, match="Unknown guard variable"):
        QuantumProgramIR("MissingGuard", 2, ops=(IfBranchOp(ClassicalCondition("c", "==", 0), ()),))
    with pytest.raises(ValueError, match="distinct"):
        GateOp("CNOT", (1, 1))


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("if (c) { x a[0]; }", "Multi-bit classical register 'c' has width 2"),
        ("if (!c) { x a[0]; }", "Multi-bit classical register 'c' has width 2"),
        ("reset a[2];", "Qubit index a"),
        ("reset unknown;", "Unknown quantum register 'unknown'"),
    ],
)
def test_openqasm_rejections(statement: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        parse_openqasm("OPENQASM 3.0; qubit[2] a; qubit[2] b; bit[2] c; " + statement)


def test_cirq_rejects_unsupported_gates_and_keys() -> None:
    a, b = cirq.LineQubit.range(2)
    with pytest.raises(ValueError, match="Unsupported Cirq gate"):
        from_cirq(cirq.Circuit(cirq.rx(0.13)(a)))
    with pytest.raises(ValueError, match="multi-bit Cirq measurement key"):
        from_cirq(cirq.Circuit(cirq.measure(a, b, key="both")))
    with pytest.raises(ValueError, match="Unsupported Cirq classical key expression"):
        from_cirq(
            cirq.Circuit(
                cirq.measure(a, key="flag"),
                cirq.X(b).with_classical_controls(Eq(Symbol("flag") + 1, 1)),
            )
        )
    with pytest.raises(ValueError, match="Unsupported Cirq classical key condition"):
        from_cirq(
            cirq.Circuit(
                cirq.measure(a, key="flag"),
                cirq.X(b).with_classical_controls(
                    cirq.KeyCondition(cirq.MeasurementKey("flag"), 0)
                ),
            )
        )
    with pytest.raises(ValueError, match="no prior measurement"):
        from_cirq(cirq.Circuit(cirq.X(b).with_classical_controls("missing")))


def test_qiskit_rejects_multibit_register_condition() -> None:
    qc = QuantumCircuit(1, 2)
    qc.measure(0, 0)
    with qc.if_test((qc.cregs[0], 1)):
        qc.x(0)
    with pytest.raises(ValueError):
        from_qiskit(qc)
