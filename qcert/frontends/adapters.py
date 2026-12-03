"""Native optional adapters for Qiskit and Cirq circuits."""

from __future__ import annotations

import operator
import re
from typing import Any

from qcert.ir import (
    ClassicalCondition,
    GateOp,
    IfBranchOp,
    MeasureOp,
    Op,
    QuantumProgramIR,
    ResetOp,
    WhileLoopOp,
    expand_derived_gate,
)

_BIT_COMPARISONS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def _bit_truth_table(condition: ClassicalCondition) -> tuple[bool, bool]:
    compare = _BIT_COMPARISONS[condition.op]
    return compare(0, condition.value), compare(1, condition.value)


def from_qiskit(qc: Any, name: str | None = None) -> QuantumProgramIR:
    """Import Clifford+T instructions and native control flow over single classical bits."""
    from qiskit import circuit
    from qiskit.circuit import library
    from qiskit.circuit.classical import expr

    used_names: set[str] = set()
    clbits: dict[Any, str] = {}
    for index, bit in enumerate(qc.clbits):
        registers = qc.find_bit(bit).registers
        if registers:
            reg, offset = registers[0]
            cvar = reg.name if len(reg) == 1 else f"{reg.name}_{offset}"
        else:
            cvar = f"c_{index}"
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cvar):
            cvar = f"c_{index}"
        while cvar in used_names:
            cvar += "_"
        clbits[bit] = cvar
        used_names.add(cvar)

    gate_classes = {
        library.HGate,
        library.XGate,
        library.YGate,
        library.ZGate,
        library.SGate,
        library.SdgGate,
        library.TGate,
        library.TdgGate,
        library.CXGate,
        library.CZGate,
        library.SwapGate,
        library.CCXGate,
        library.IGate,
    }

    def condition_node(condition: Any, bits: dict[Any, str]) -> ClassicalCondition:
        if isinstance(condition, tuple):
            bit, value = condition
        else:
            inverted = False
            while isinstance(condition, expr.Unary) and condition.op == expr.Unary.Op.LOGIC_NOT:
                inverted = not inverted
                condition = condition.operand
            if isinstance(condition, expr.Var):
                bit, value = condition.var, int(not inverted)
            elif isinstance(condition, expr.Binary) and condition.op in (
                expr.Binary.Op.EQUAL,
                expr.Binary.Op.NOT_EQUAL,
            ):
                lhs, rhs = condition.left, condition.right
                if isinstance(lhs, expr.Value):
                    lhs, rhs = rhs, lhs
                if not isinstance(lhs, expr.Var) or not isinstance(rhs, expr.Value):
                    # Qiskit accepts valid comparisons that the single-variable IR cannot encode.
                    raise ValueError(  # noqa: TRY004
                        f"Unsupported Qiskit classical comparison: {condition!r}"
                    )
                bit, value = lhs.var, rhs.value
                if value in (0, 1) and inverted != (condition.op == expr.Binary.Op.NOT_EQUAL):
                    value = 1 - value
            else:
                raise ValueError(f"Unsupported Qiskit classical predicate: {condition!r}")
        if isinstance(bit, circuit.ClassicalRegister):
            if len(bit) != 1:
                raise ValueError(f"Unsupported Qiskit multi-bit predicate on register {bit.name!r}")
            bit = bit[0]
        if bit not in bits or value not in (0, 1):
            raise ValueError("Qiskit predicates must compare a declared classical bit to 0 or 1")
        return ClassicalCondition(bits[bit], "==", int(value))

    def read_block(block: Any, wires: dict[Any, int], bits: dict[Any, str]) -> tuple[Op, ...]:
        ops: list[Op] = []
        for inst in block.data:
            operation = inst.operation
            qubits = tuple(wires[q] for q in inst.qubits)
            cvars = tuple(bits[c] for c in inst.clbits)
            if isinstance(operation, (circuit.IfElseOp, circuit.WhileLoopOp)):
                condition = condition_node(operation.condition, bits)
                bodies = [
                    read_block(
                        body,
                        dict(zip(body.qubits, qubits, strict=True)),
                        dict(zip(body.clbits, cvars, strict=True)),
                    )
                    for body in operation.blocks
                ]
                if isinstance(operation, circuit.IfElseOp):
                    ops.append(
                        IfBranchOp(condition, bodies[0], bodies[1] if len(bodies) > 1 else ())
                    )
                else:
                    ops.append(WhileLoopOp(condition, bodies[0]))
            elif operation.base_class is circuit.Measure:
                ops.append(MeasureOp(qubits[0], cvars[0]))
            elif operation.base_class is circuit.Reset:
                ops.append(ResetOp(qubits[0]))
            elif operation.base_class is circuit.Barrier:
                continue
            elif operation.base_class in gate_classes:
                ops.extend(expand_derived_gate(operation.name, qubits))
            else:
                raise ValueError(f"Unsupported Qiskit instruction {operation.name!r}")
        return tuple(ops)

    return QuantumProgramIR(
        name=name or qc.name or "QiskitCircuit",
        num_qubits=qc.num_qubits,
        classical_vars=tuple(clbits.values()),
        ops=read_block(qc, {q: i for i, q in enumerate(qc.qubits)}, clbits),
        source_format="qiskit",
    )


def to_qiskit(ir: QuantumProgramIR) -> Any:
    """Export to a native Qiskit QuantumCircuit."""
    from qiskit import ClassicalRegister, QuantumCircuit, QuantumRegister
    from qiskit.circuit.classical import expr, types

    qreg_name = "q"
    while qreg_name in ir.classical_vars:
        qreg_name += "_"
    qc = QuantumCircuit(QuantumRegister(ir.num_qubits, qreg_name), name=ir.name)
    clbits = {}
    for name in ir.classical_vars:
        register = ClassicalRegister(1, name)
        qc.add_register(register)
        clbits[name] = register[0]

    gates = {
        "H": qc.h,
        "X": qc.x,
        "Y": qc.y,
        "Z": qc.z,
        "S": qc.s,
        "T": qc.t,
        "CNOT": qc.cx,
        "SWAP": qc.swap,
        "TOFF": qc.ccx,
    }

    def predicate(condition: ClassicalCondition) -> Any:
        on_zero, on_one = _bit_truth_table(condition)
        if on_zero == on_one:
            return expr.Value(on_one, types.Bool())
        return clbits[condition.cvar], on_one

    def append_ops(ops: tuple[Op, ...]) -> None:
        for op in ops:
            if isinstance(op, GateOp):
                gates[op.gate](*op.wires)
            elif isinstance(op, MeasureOp):
                qc.measure(op.wire, clbits[op.cvar])
            elif isinstance(op, ResetOp):
                qc.reset(qc.qubits if op.wire is None else op.wire)
            elif isinstance(op, IfBranchOp):
                with qc.if_test(predicate(op.condition)) as otherwise:
                    append_ops(op.then_ops)
                if op.else_ops:
                    with otherwise:
                        append_ops(op.else_ops)
            elif isinstance(op, WhileLoopOp):
                with qc.while_loop(predicate(op.condition)):
                    append_ops(op.body_ops)

    append_ops(ir.ops)
    return qc


def from_cirq(circuit: Any, name: str = "CirqCircuit") -> QuantumProgramIR:
    """Import qubit gates and controls on the latest result of single-bit measurement keys."""
    import cirq
    from sympy import Equality, Symbol

    qubits = sorted(circuit.all_qubits())
    if any(q.dimension != 2 for q in qubits):
        raise ValueError("Cirq adapters only support dimension-2 qubits")
    qmap = {q: i for i, q in enumerate(qubits)}
    keys: dict[Any, str] = {}
    gates = (
        (cirq.H, "h"),
        (cirq.X, "x"),
        (cirq.Y, "y"),
        (cirq.Z, "z"),
        (cirq.S, "s"),
        (cirq.S**-1, "sdg"),
        (cirq.T, "t"),
        (cirq.T**-1, "tdg"),
        (cirq.CNOT, "cx"),
        (cirq.CZ, "cz"),
        (cirq.SWAP, "swap"),
        (cirq.CCX, "ccx"),
        (cirq.I, "id"),
    )

    def read_ops(operation: Any) -> tuple[Op, ...]:
        operation = operation.untagged
        if isinstance(operation, cirq.ClassicallyControlledOperation):
            conditions = []
            for control in operation.classical_controls:
                if isinstance(control, cirq.KeyCondition) and control.index == -1:
                    key, value = control.key, 1
                elif isinstance(control, cirq.SympyCondition) and isinstance(
                    control.expr, Equality
                ):
                    lhs, rhs = control.expr.args
                    if isinstance(rhs, Symbol):
                        lhs, rhs = rhs, lhs
                    if not isinstance(lhs, Symbol) or rhs not in (0, 1):
                        raise ValueError(f"Unsupported Cirq classical key expression {control!r}")
                    key, value = cirq.MeasurementKey.parse_serialized(lhs.name), int(rhs)
                else:
                    raise ValueError(f"Unsupported Cirq classical key condition {control!r}")
                if key not in keys:
                    raise ValueError(f"Cirq control key {key!s} has no prior measurement")
                conditions.append(ClassicalCondition(keys[key], "==", value))
            ops = read_ops(operation.without_classical_controls())
            for cond in sorted(conditions, key=lambda c: (c.cvar, c.op, c.value), reverse=True):
                ops = (IfBranchOp(cond, ops),)
            return ops

        gate = operation.gate
        wires = tuple(qmap[q] for q in operation.qubits)
        if isinstance(gate, cirq.MeasurementGate):
            key = cirq.measurement_key_obj(operation)
            if len(wires) != 1:
                raise ValueError(f"Unsupported multi-bit Cirq measurement key {key!s}")
            if any(gate.invert_mask) or gate.confusion_map:
                raise ValueError(f"Unsupported inverted or noisy Cirq measurement key {key!s}")
            if key.path or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key.name):
                raise ValueError(f"Unsupported Cirq measurement key name {key!s}")
            keys[key] = key.name
            return (MeasureOp(wires[0], key.name),)
        if isinstance(gate, cirq.ResetChannel):
            return (ResetOp(wires[0]),)
        for candidate, gate_name in gates:
            if candidate == gate:
                return tuple(expand_derived_gate(gate_name, wires))
        raise ValueError(f"Unsupported Cirq gate {gate!s}. Decompose into Clifford+T first.")

    ops = tuple(op for moment in circuit for operation in moment for op in read_ops(operation))
    return QuantumProgramIR(
        name=name,
        num_qubits=len(qubits),
        classical_vars=tuple(keys.values()),
        ops=ops,
        source_format="cirq",
    )


def to_cirq(ir: QuantumProgramIR) -> Any:
    """Export native Cirq gates, resets, measurements and measurement-key control."""
    import cirq
    from sympy import Eq, Symbol

    circuit = cirq.Circuit()
    qubits = cirq.LineQubit.range(ir.num_qubits)
    gates = {
        "H": cirq.H,
        "X": cirq.X,
        "Y": cirq.Y,
        "Z": cirq.Z,
        "S": cirq.S,
        "T": cirq.T,
        "CNOT": cirq.CNOT,
        "SWAP": cirq.SWAP,
        "TOFF": cirq.CCX,
    }
    measured_keys: set[str] = set()

    def append_op(op: Any, controls: tuple[Any, ...]) -> None:
        if controls:
            op = op.with_classical_controls(*controls)
        circuit.append(op, strategy=cirq.InsertStrategy.NEW)

    def append_ops(ops: tuple[Op, ...], controls: tuple[Any, ...] = ()) -> None:
        for op in ops:
            if isinstance(op, GateOp):
                append_op(gates[op.gate].on(*(qubits[w] for w in op.wires)), controls)
            elif isinstance(op, MeasureOp):
                if controls:
                    raise ValueError("Cirq does not support classically controlled measurements")
                append_op(cirq.measure(qubits[op.wire], key=op.cvar), controls)
                measured_keys.add(op.cvar)
            elif isinstance(op, ResetOp):
                targets = qubits if op.wire is None else [qubits[op.wire]]
                for qubit in targets:
                    append_op(cirq.reset(qubit), controls)
            elif isinstance(op, IfBranchOp):
                cvar = op.condition.cvar
                on_zero, on_one = _bit_truth_table(op.condition)
                if on_zero == on_one:
                    append_ops(op.then_ops if on_one else op.else_ops, controls)
                    continue
                if cvar not in measured_keys:
                    raise ValueError(f"Cirq control key {cvar!r} has no prior measurement")
                key = cirq.MeasurementKey(cvar)
                one = cirq.KeyCondition(key)
                zero = cirq.SympyCondition(Eq(Symbol(cvar), 0))
                then_control, else_control = (one, zero) if on_one else (zero, one)
                append_ops(op.then_ops, (*controls, then_control))
                append_ops(op.else_ops, (*controls, else_control))
            elif isinstance(op, WhileLoopOp):
                raise NotImplementedError("Cirq does not support dynamic while loops")

    append_ops(ir.ops)
    idle_qubits = set(qubits) - circuit.all_qubits()
    if idle_qubits:
        # Cirq only includes qubits referenced by operations.
        circuit.append(cirq.Moment(cirq.I(q) for q in sorted(idle_qubits)))
    return circuit
