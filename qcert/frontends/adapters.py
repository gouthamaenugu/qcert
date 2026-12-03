"""Optional zero-hard-dependency adapters for Qiskit and Cirq circuits."""

from __future__ import annotations

from typing import Any

from qcert.frontends.openqasm import parse_openqasm
from qcert.ir import GateOp, MeasureOp, Op, QuantumProgramIR, expand_derived_gate


def from_qiskit(qc: Any, name: str | None = None) -> QuantumProgramIR:
    """Convert a Qiskit `QuantumCircuit` into `QuantumProgramIR`.

    Uses `qiskit.qasm3.dumps` when available (preserving dynamic `if_test` / `while_loop`),
    falling back to direct instruction walk for static / measurement circuits.
    """
    circuit_name = name or getattr(qc, "name", "QiskitCircuit") or "QiskitCircuit"
    try:
        from qiskit import qasm3  # type: ignore[import-not-found]

        qasm_str = qasm3.dumps(qc)
        return parse_openqasm(qasm_str, name=circuit_name)
    except ImportError:
        pass

    # Duck-typed fallback for lightweight objects / older Qiskit versions
    qubit_index = {q: i for i, q in enumerate(qc.qubits)}
    clbit_names = [f"c_{i}" for i in range(len(qc.clbits))]
    clbit_index = {c: clbit_names[i] for i, c in enumerate(qc.clbits)}
    ops: list[Op] = []
    for inst in qc.data:
        op_name = inst.operation.name.lower()
        q_wires = tuple(qubit_index[q] for q in inst.qubits)
        if op_name == "measure":
            ops.append(MeasureOp(wire=q_wires[0], cvar=clbit_index[inst.clbits[0]]))
        elif op_name == "barrier":
            continue
        else:
            ops.extend(expand_derived_gate(op_name, q_wires))
    return QuantumProgramIR(
        name=circuit_name,
        num_qubits=len(qc.qubits),
        classical_vars=tuple(clbit_names),
        ops=tuple(ops),
        source_format="qiskit",
    )


def from_cirq(circuit: Any, name: str = "CirqCircuit") -> QuantumProgramIR:
    """Convert a Cirq `cirq.Circuit` into `QuantumProgramIR`."""
    qubits = sorted(circuit.all_qubits())
    qmap = {q: i for i, q in enumerate(qubits)}
    ops: list[Op] = []
    cvars: list[str] = []

    cirq_gate_map = {
        "X": "x",
        "Y": "y",
        "Z": "z",
        "H": "h",
        "S": "s",
        "S**-1": "sdg",
        "T": "t",
        "T**-1": "tdg",
        "CNOT": "cnot",
        "CX": "cnot",
        "SWAP": "swap",
        "CZ": "cz",
        "TOFFOLI": "toffoli",
        "CCX": "toffoli",
    }

    for moment in circuit:
        for op in moment.operations:
            g_str = str(op.gate)
            wires = tuple(qmap[q] for q in op.qubits)
            if g_str.startswith("M(") or getattr(op.gate, "key", None) is not None:
                key = getattr(op.gate, "key", f"m_{len(cvars)}")
                for idx, w in enumerate(wires):
                    cvar = key if len(wires) == 1 else f"{key}_{idx}"
                    if cvar not in cvars:
                        cvars.append(cvar)
                    ops.append(MeasureOp(wire=w, cvar=cvar))
            elif g_str in cirq_gate_map:
                ops.extend(expand_derived_gate(cirq_gate_map[g_str], wires))
            else:
                raise ValueError(
                    f"Unsupported Cirq gate '{g_str}'. Decompose into Clifford+T first."
                )

    return QuantumProgramIR(
        name=name,
        num_qubits=len(qubits),
        classical_vars=tuple(cvars),
        ops=tuple(ops),
        source_format="cirq",
    )


def to_qiskit(ir: QuantumProgramIR) -> Any:
    """Export a `QuantumProgramIR` into a Qiskit `QuantumCircuit` (requires qiskit)."""
    from qiskit import qasm3  # type: ignore[import-not-found]
    from qcert.frontends.openqasm import emit_openqasm3

    return qasm3.loads(emit_openqasm3(ir))
