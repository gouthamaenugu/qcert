"""Typed intermediate representation bridging OpenQASM 3 / Qiskit / Cirq and
Google DeepMind's `formal-quantum-computation` Lean 4 library.

Matches the primitive gate vocabulary of `QuantumComputation.Circuits.Gates`:
  1-qubit: X, Y, Z, H, S, T
  2-qubit: CNOT, SWAP
  3-qubit: TOFF
and standard exact Clifford+T decompositions proved in `QuantumComputation`:
  Sdg = Z · S  (`Qubit.Z_mul_S_eq_S_inv`)
  Tdg = Z · S · T (`Qubit.Z_mul_S_mul_T_eq_T_inv`)
  CZ(c, t) = H(t) · CNOT(c, t) · H(t)
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

PrimitiveGateName = Literal["X", "Y", "Z", "H", "S", "T", "CNOT", "SWAP", "TOFF"]

GATE_ARITY: dict[PrimitiveGateName, int] = {
    "X": 1,
    "Y": 1,
    "Z": 1,
    "H": 1,
    "S": 1,
    "T": 1,
    "CNOT": 2,
    "SWAP": 2,
    "TOFF": 3,
}


@dataclass(frozen=True)
class GateOp:
    """Application of a primitive gate to ordered physical wires."""

    gate: PrimitiveGateName
    wires: tuple[int, ...]

    def __post_init__(self) -> None:
        if self.gate not in GATE_ARITY:
            raise ValueError(f"Unsupported primitive gate: {self.gate}")
        expected = GATE_ARITY[self.gate]
        if len(self.wires) != expected:
            raise ValueError(
                f"Gate {self.gate} expects {expected} wires, got {len(self.wires)}"
            )
        if any(type(w) is not int or w < 0 for w in self.wires):
            raise ValueError(f"Wire indices must be non-negative integers: {self.wires}")
        if len(set(self.wires)) != len(self.wires):
            raise ValueError(f"Gate {self.gate} wires must be distinct: {self.wires}")


@dataclass(frozen=True)
class MeasureOp:
    """Mid-circuit single-qubit computational-basis measurement into a classical var."""

    wire: int
    cvar: str


@dataclass(frozen=True)
class ResetOp:
    """Whole-register or single-qubit reset (maps to QProg.qSet when whole-system)."""

    wire: int | None = None


@dataclass(frozen=True)
class ClassicalCondition:
    """Decidable classical guard over the Lean `Store Var` (Var -> Int)."""

    cvar: str
    op: Literal["==", "!=", "<", "<=", ">", ">="]
    value: int

    def to_lean_predicate(self, var_type_prefix: str = "") -> str:
        ref = f"{var_type_prefix}.«{self.cvar}»" if var_type_prefix else self.cvar
        op_map = {
            "==": "=",
            "!=": "≠",
            "<": "<",
            "<=": "≤",
            ">": ">",
            ">=": "≥",
        }
        return f"fun σ ↦ σ {ref} {op_map[self.op]} {self.value}"

    def to_qasm(self) -> str:
        return f"{self.cvar} {self.op} {self.value}"


@dataclass(frozen=True)
class IfBranchOp:
    """Classically controlled branch (`DynamicCircuit.qIf` / `QProg.qIf`)."""

    condition: ClassicalCondition
    then_ops: tuple[Op, ...]
    else_ops: tuple[Op, ...] = ()


@dataclass(frozen=True)
class WhileLoopOp:
    """Classically controlled repeat-until-success loop (`QProg.qWhile`)."""

    condition: ClassicalCondition
    body_ops: tuple[Op, ...]


Op = GateOp | MeasureOp | ResetOp | IfBranchOp | WhileLoopOp


def _walk_ops(ops: tuple[Op, ...]) -> Iterator[Op]:
    for op in ops:
        yield op
        if isinstance(op, IfBranchOp):
            yield from _walk_ops(op.then_ops)
            yield from _walk_ops(op.else_ops)
        elif isinstance(op, WhileLoopOp):
            yield from _walk_ops(op.body_ops)


@dataclass(frozen=True)
class CostPolicy:
    """Natural-number cost model aligned with `ResourceCounting.CostModel` plus
    classical-control weights (`branch_cost`, `loop_guard_cost`)."""

    name: str = "t_count"
    gate_weights: dict[PrimitiveGateName, int] = field(
        default_factory=lambda: {"T": 1, "TOFF": 4}
    )
    measurement_cost: int = 0
    reset_cost: int = 0
    assignment_cost: int = 0
    branch_cost: int = 0
    loop_guard_cost: int = 0

    def gate_cost(self, gate: PrimitiveGateName) -> int:
        return self.gate_weights.get(gate, 0)

    @classmethod
    def t_count(cls) -> CostPolicy:
        """Pure T-gate count (Toffoli = 4 T gates in standard fault-tolerant decomposition)."""
        return cls(name="t_count", gate_weights={"T": 1, "TOFF": 4})

    @classmethod
    def t_gate_only(cls) -> CostPolicy:
        """Strict primitive T-gate count (T = 1, all others = 0)."""
        return cls(name="t_gate_only", gate_weights={"T": 1})

    @classmethod
    def all_gates(cls) -> CostPolicy:
        """Unit cost per primitive gate."""
        return cls(
            name="all_gates",
            gate_weights={g: 1 for g in GATE_ARITY},
        )

    @classmethod
    def ftqc_with_control(
        cls, t_weight: int = 1, toff_weight: int = 4, measure_weight: int = 1, branch_weight: int = 1
    ) -> CostPolicy:
        """Joint quantum + classical control-flow cost model."""
        return cls(
            name="ftqc_with_control",
            gate_weights={"T": t_weight, "TOFF": toff_weight},
            measurement_cost=measure_weight,
            branch_cost=branch_weight,
            loop_guard_cost=branch_weight,
        )


@dataclass(frozen=True)
class ResourceSummary:
    """Syntactic worst-case resource breakdown of a `QuantumProgramIR`."""

    num_qubits: int
    classical_vars: tuple[str, ...]
    gate_counts: dict[str, int]
    total_gates: int
    t_count: int
    toffoli_count: int
    measurements: int
    branches: int
    loops: int
    has_dynamic_control: bool
    has_loops: bool
    spacetime_volume_qt: int


@dataclass(frozen=True)
class QuantumProgramIR:
    """Top-level intermediate representation for a quantum program."""

    name: str
    num_qubits: int
    classical_vars: tuple[str, ...] = ()
    ops: tuple[Op, ...] = ()
    source_format: str = "openqasm3"

    def __post_init__(self) -> None:
        if type(self.num_qubits) is not int or self.num_qubits < 1:
            raise ValueError("num_qubits must be a positive integer")
        for name in self.classical_vars:
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                raise ValueError(f"Invalid classical variable name: {name!r}")
        known_vars = set(self.classical_vars)
        if len(known_vars) != len(self.classical_vars):
            raise ValueError("Duplicate classical variable name")
        self._validate_ops(self.ops, known_vars)

    def _validate_wire(self, wire: int) -> None:
        if type(wire) is not int or not 0 <= wire < self.num_qubits:
            raise ValueError(f"Wire {wire} out of range for {self.num_qubits}-qubit circuit")

    def _validate_ops(self, ops: tuple[Op, ...], known_vars: set[str]) -> None:
        for op in ops:
            if isinstance(op, GateOp):
                for wire in op.wires:
                    self._validate_wire(wire)
            elif isinstance(op, MeasureOp):
                self._validate_wire(op.wire)
                if op.cvar not in known_vars:
                    raise ValueError(f"Unknown classical variable: {op.cvar}")
            elif isinstance(op, ResetOp):
                if op.wire is not None:
                    self._validate_wire(op.wire)
            elif isinstance(op, IfBranchOp):
                if op.condition.cvar not in known_vars:
                    raise ValueError(f"Unknown guard variable: {op.condition.cvar}")
                self._validate_ops(op.then_ops, known_vars)
                self._validate_ops(op.else_ops, known_vars)
            elif isinstance(op, WhileLoopOp):
                if op.condition.cvar not in known_vars:
                    raise ValueError(f"Unknown loop guard variable: {op.condition.cvar}")
                self._validate_ops(op.body_ops, known_vars)

    @property
    def is_static_circuit(self) -> bool:
        return all(isinstance(op, GateOp) for op in self.ops)

    @property
    def has_loops(self) -> bool:
        return any(isinstance(op, WhileLoopOp) for op in _walk_ops(self.ops))

    @property
    def has_resets(self) -> bool:
        return any(isinstance(op, ResetOp) for op in _walk_ops(self.ops))

    @property
    def has_local_resets(self) -> bool:
        return any(isinstance(op, ResetOp) and op.wire is not None for op in _walk_ops(self.ops))

    def summarize(self) -> ResourceSummary:
        """Compute worst-case syntactic counts matching `DynamicCircuit.count`."""
        def _count_ops(ops: tuple[Op, ...]) -> tuple[dict[str, int], int, int, int]:
            gates: dict[str, int] = {}
            meas = 0
            branches = 0
            loops = 0
            for op in ops:
                if isinstance(op, GateOp):
                    gates[op.gate] = gates.get(op.gate, 0) + 1
                elif isinstance(op, MeasureOp):
                    meas += 1
                elif isinstance(op, IfBranchOp):
                    branches += 1
                    gt, mt, bt, lt = _count_ops(op.then_ops)
                    ge, me, be, le = _count_ops(op.else_ops)
                    for k in set(gt) | set(ge):
                        gates[k] = gates.get(k, 0) + max(gt.get(k, 0), ge.get(k, 0))
                    meas += max(mt, me)
                    branches += bt + be
                    loops += lt + le
                elif isinstance(op, WhileLoopOp):
                    loops += 1
                    gb, mb, bb, lb = _count_ops(op.body_ops)
                    for k, v in gb.items():
                        gates[k] = gates.get(k, 0) + v
                    meas += mb
                    branches += bb
                    loops += lb
            return gates, meas, branches, loops

        gates, meas, branches, loops = _count_ops(self.ops)
        t_count = gates.get("T", 0)
        toff_count = gates.get("TOFF", 0)
        effective_t = t_count + 4 * toff_count
        return ResourceSummary(
            num_qubits=self.num_qubits,
            classical_vars=self.classical_vars,
            gate_counts=gates,
            total_gates=sum(gates.values()),
            t_count=t_count,
            toffoli_count=toff_count,
            measurements=meas,
            branches=branches,
            loops=loops,
            has_dynamic_control=(meas > 0 or branches > 0 or loops > 0),
            has_loops=(loops > 0),
            spacetime_volume_qt=self.num_qubits * effective_t,
        )


def expand_derived_gate(name: str, wires: tuple[int, ...]) -> list[GateOp]:
    """Expand standard non-primitive Clifford+T gates into DeepMind's `PrimitiveGate` basis.

    Uses the exact identities proved in `QuantumComputation.Circuits.Gates`:
    - `sdg q`  -> `z q; s q` (`Qubit.Z_mul_S_eq_S_inv`)
    - `tdg q`  -> `z q; s q; t q` (`Qubit.Z_mul_S_mul_T_eq_T_inv`)
    - `cz c,t` -> `h t; cnot c,t; h t`
    """
    key = name.lower()
    direct: dict[str, PrimitiveGateName] = {
        "x": "X",
        "y": "Y",
        "z": "Z",
        "h": "H",
        "s": "S",
        "t": "T",
        "cx": "CNOT",
        "cnot": "CNOT",
        "swap": "SWAP",
        "ccx": "TOFF",
        "toff": "TOFF",
        "toffoli": "TOFF",
    }
    if key in direct:
        return [GateOp(direct[key], wires)]
    if key == "sdg":
        (q,) = wires
        return [GateOp("Z", (q,)), GateOp("S", (q,))]
    if key == "tdg":
        (q,) = wires
        return [GateOp("Z", (q,)), GateOp("S", (q,)), GateOp("T", (q,))]
    if key == "cz":
        c, t = wires
        return [GateOp("H", (t,)), GateOp("CNOT", (c, t)), GateOp("H", (t,))]
    if key == "id" or key == "i":
        return []
    raise ValueError(
        f"Unsupported gate '{name}'. Admitted Clifford+T basis: "
        f"{sorted(direct)} + ['sdg', 'tdg', 'cz', 'id']"
    )
