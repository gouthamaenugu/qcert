"""OpenQASM 2.0 / 3.0 parser and emitter for `qcert`.

Supports:
- `OPENQASM 3.0;` and `OPENQASM 2.0;` headers + `include ...;`
- Register declarations: `qubit[n] q;`, `bit[m] c;`, `qreg q[n];`, `creg c[m];`
- Clifford+T gates (+ automatic exact expansion of `sdg`, `tdg`, `cz`, `id`)
- Mid-circuit measurements: `c[0] = measure q[0];` and `measure q[0] -> c[0];`
- Reset: `reset q;` and `reset q[0];`
- Classical branching: `if (c[0] == 1) { ... } else { ... }`, including bit predicates
- Classical repeat-until-success loops: `while (c[0] != 0) { ... }`
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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


@dataclass
class _Token:
    kind: str
    value: str
    pos: int


_TOKEN_SPEC = [
    ("COMMENT_LINE", r"//[^\n]*"),
    ("COMMENT_BLOCK", r"/\*[\s\S]*?\*/"),
    ("STRING", r'"[^"]*"'),
    ("ARROW", r"->"),
    ("COMP", r"==|!=|<=|>=|<|>"),
    ("NOT", r"!"),
    ("NUMBER", r"-?\d+(?:\.\d+)?"),
    ("IDENT", r"[A-Za-z_][A-Za-z0-9_]*"),
    ("LBRACK", r"\["),
    ("RBRACK", r"\]"),
    ("LPAREN", r"\("),
    ("RPAREN", r"\)"),
    ("LBRACE", r"\{"),
    ("RBRACE", r"\}"),
    ("SEMI", r";"),
    ("COMMA", r","),
    ("EQ", r"="),
    ("WS", r"\s+"),
]

_MASTER_RE = re.compile("|".join(f"(?P<{k}>{p})" for k, p in _TOKEN_SPEC))


def _tokenize(src: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    while pos < len(src):
        m = _MASTER_RE.match(src, pos)
        if not m:
            snippet = src[pos : pos + 20].replace("\n", "\\n")
            raise ValueError(f"Unexpected token near offset {pos}: '{snippet}'")
        kind = m.lastgroup
        assert kind is not None
        if kind not in ("WS", "COMMENT_LINE", "COMMENT_BLOCK"):
            tokens.append(_Token(kind, m.group(0), pos))
        pos = m.end()
    return tokens


class _QASMParser:
    def __init__(self, tokens: list[_Token], name: str) -> None:
        self.tokens = tokens
        self.idx = 0
        self.name = name
        self.qregs: dict[str, tuple[int, int]] = {}  # reg_name -> (offset, size)
        self.total_qubits = 0
        self.cregs: dict[str, int] = {}  # reg_name -> size
        self.classical_vars: list[str] = []

    def _peek(self, offset: int = 0) -> _Token | None:
        i = self.idx + offset
        return self.tokens[i] if i < len(self.tokens) else None

    def _pop(self, expected_kind: str | None = None, expected_val: str | None = None) -> _Token:
        tok = self._peek()
        if tok is None:
            raise ValueError(f"Unexpected end of OpenQASM input (expected {expected_kind or expected_val})")
        if expected_kind and tok.kind != expected_kind:
            raise ValueError(f"Expected {expected_kind} at {tok.pos}, got {tok.kind}('{tok.value}')")
        if expected_val and tok.value != expected_val:
            raise ValueError(f"Expected '{expected_val}' at {tok.pos}, got '{tok.value}'")
        self.idx += 1
        return tok

    def _add_qreg(self, name: str, size: int) -> None:
        if name in self.qregs:
            raise ValueError(f"Duplicate quantum register '{name}'")
        if size < 1:
            raise ValueError(f"Quantum register '{name}' must have positive size")
        self.qregs[name] = (self.total_qubits, size)
        self.total_qubits += size

    def _add_creg(self, name: str, size: int) -> None:
        if name in self.cregs:
            raise ValueError(f"Duplicate classical register '{name}'")
        if size < 1:
            raise ValueError(f"Classical register '{name}' must have positive size")
        self.cregs[name] = size
        if size == 1:
            self.classical_vars.append(name)
        else:
            for i in range(size):
                self.classical_vars.append(f"{name}_{i}")

    def _resolve_qubit(self) -> int:
        reg = self._pop("IDENT").value
        if reg not in self.qregs:
            raise ValueError(f"Unknown quantum register '{reg}'")
        base, size = self.qregs[reg]
        if self._peek() and self._peek().kind == "LBRACK":  # type: ignore[union-attr]
            self._pop("LBRACK")
            index = int(self._pop("NUMBER").value)
            self._pop("RBRACK")
            if index < 0 or index >= size:
                raise ValueError(f"Qubit index {reg}[{index}] out of range (size {size})")
            return base + index
        if size != 1:
            raise ValueError(f"Register '{reg}' has size {size}; explicit index required")
        return base

    def _resolve_cvar(self) -> str:
        reg = self._pop("IDENT").value
        if reg not in self.cregs:
            raise ValueError(f"Unknown classical register '{reg}'")
        size = self.cregs[reg]
        if self._peek() and self._peek().kind == "LBRACK":  # type: ignore[union-attr]
            self._pop("LBRACK")
            index = int(self._pop("NUMBER").value)
            self._pop("RBRACK")
            if index < 0 or index >= size:
                raise ValueError(f"Bit index {reg}[{index}] out of range (size {size})")
            return reg if size == 1 and index == 0 else f"{reg}_{index}"
        if size != 1:
            raise ValueError(
                f"Multi-bit classical register '{reg}' has width {size}; explicit index required"
            )
        return reg

    def parse(self) -> QuantumProgramIR:
        ops = self._parse_block(top_level=True)
        if self.total_qubits == 0:
            raise ValueError("No quantum registers declared in OpenQASM program")
        return QuantumProgramIR(
            name=self.name,
            num_qubits=self.total_qubits,
            classical_vars=tuple(self.classical_vars),
            ops=tuple(ops),
            source_format="openqasm3",
        )

    def _parse_block(self, top_level: bool = False) -> list[Op]:
        ops: list[Op] = []
        while self._peek() is not None:
            tok = self._peek()
            assert tok is not None
            if tok.kind == "RBRACE":
                if top_level:
                    raise ValueError(f"Unexpected '}}' at offset {tok.pos}")
                break
            val = tok.value
            if val == "OPENQASM":
                self._pop("IDENT", "OPENQASM")
                self._pop("NUMBER")
                self._pop("SEMI")
            elif val == "include":
                self._pop("IDENT", "include")
                self._pop("STRING")
                self._pop("SEMI")
            elif val == "qubit":
                self._pop("IDENT", "qubit")
                size = 1
                if self._peek() and self._peek().kind == "LBRACK":  # type: ignore[union-attr]
                    self._pop("LBRACK")
                    size = int(self._pop("NUMBER").value)
                    self._pop("RBRACK")
                reg_name = self._pop("IDENT").value
                self._pop("SEMI")
                self._add_qreg(reg_name, size)
            elif val == "bit":
                self._pop("IDENT", "bit")
                size = 1
                if self._peek() and self._peek().kind == "LBRACK":  # type: ignore[union-attr]
                    self._pop("LBRACK")
                    size = int(self._pop("NUMBER").value)
                    self._pop("RBRACK")
                reg_name = self._pop("IDENT").value
                self._pop("SEMI")
                self._add_creg(reg_name, size)
            elif val == "qreg":
                self._pop("IDENT", "qreg")
                reg_name = self._pop("IDENT").value
                self._pop("LBRACK")
                size = int(self._pop("NUMBER").value)
                self._pop("RBRACK")
                self._pop("SEMI")
                self._add_qreg(reg_name, size)
            elif val == "creg":
                self._pop("IDENT", "creg")
                reg_name = self._pop("IDENT").value
                self._pop("LBRACK")
                size = int(self._pop("NUMBER").value)
                self._pop("RBRACK")
                self._pop("SEMI")
                self._add_creg(reg_name, size)
            elif val == "barrier":
                while self._peek() and self._peek().kind != "SEMI":  # type: ignore[union-attr]
                    self._pop()
                self._pop("SEMI")
            elif val == "reset":
                self._pop()
                following = self._peek(1)
                if following is not None and following.kind == "SEMI":
                    reg = self._pop("IDENT").value
                    if reg not in self.qregs:
                        raise ValueError(f"Unknown quantum register '{reg}'")
                    base, size = self.qregs[reg]
                    ops.extend(ResetOp(wire) for wire in range(base, base + size))
                else:
                    ops.append(ResetOp(self._resolve_qubit()))
                self._pop("SEMI")
            elif val == "measure":
                # OpenQASM 2 style: measure q[0] -> c[0];
                self._pop("IDENT", "measure")
                wire = self._resolve_qubit()
                self._pop("ARROW")
                cvar = self._resolve_cvar()
                self._pop("SEMI")
                ops.append(MeasureOp(wire=wire, cvar=cvar))
            elif val == "if":
                ops.append(self._parse_if())
            elif val == "while":
                ops.append(self._parse_while())
            elif val in self.cregs:
                # OpenQASM 3 style: c[0] = measure q[0];
                cvar = self._resolve_cvar()
                self._pop("EQ")
                self._pop("IDENT", "measure")
                wire = self._resolve_qubit()
                self._pop("SEMI")
                ops.append(MeasureOp(wire=wire, cvar=cvar))
            else:
                gate_name = self._pop("IDENT").value
                wires: list[int] = [self._resolve_qubit()]
                while self._peek() and self._peek().kind == "COMMA":  # type: ignore[union-attr]
                    self._pop("COMMA")
                    wires.append(self._resolve_qubit())
                self._pop("SEMI")
                ops.extend(expand_derived_gate(gate_name, tuple(wires)))
        return ops

    def _parse_condition(self) -> ClassicalCondition:
        self._pop("LPAREN")
        tok = self._peek()
        negated = tok is not None and tok.kind == "NOT"
        if negated:
            self._pop("NOT")
        cvar = self._resolve_cvar()
        tok = self._peek()
        if tok is not None and tok.kind == "RPAREN":
            self._pop("RPAREN")
            return ClassicalCondition(cvar, "==", int(not negated))
        if negated:
            raise ValueError("Expected ')' after negated classical bit")
        comp = self._pop("COMP").value
        rhs = self._peek()
        if rhs is not None and rhs.value in ("true", "false"):
            val = int(self._pop().value == "true")
        else:
            val = int(self._pop("NUMBER").value)
        self._pop("RPAREN")
        return ClassicalCondition(cvar=cvar, op=comp, value=val)  # type: ignore[arg-type]

    def _parse_stmt_or_block(self) -> list[Op]:
        if self._peek() and self._peek().kind == "LBRACE":  # type: ignore[union-attr]
            self._pop("LBRACE")
            body = self._parse_block(top_level=False)
            self._pop("RBRACE")
            return body
        # Single-statement body (OpenQASM 2 `if (c == 1) x q[0];`)
        # Parse exactly one statement by consuming up to matching `;`
        sub_tokens: list[_Token] = []
        while self._peek() is not None:
            t = self._pop()
            sub_tokens.append(t)
            if t.kind == "SEMI":
                break
        sub = _QASMParser(sub_tokens, self.name)
        sub.qregs = self.qregs
        sub.total_qubits = self.total_qubits
        sub.cregs = self.cregs
        sub.classical_vars = self.classical_vars
        return sub._parse_block(top_level=True)

    def _parse_if(self) -> IfBranchOp:
        self._pop("IDENT", "if")
        cond = self._parse_condition()
        then_ops = self._parse_stmt_or_block()
        else_ops: list[Op] = []
        if self._peek() and self._peek().value == "else":  # type: ignore[union-attr]
            self._pop("IDENT", "else")
            else_ops = self._parse_stmt_or_block()
        return IfBranchOp(condition=cond, then_ops=tuple(then_ops), else_ops=tuple(else_ops))

    def _parse_while(self) -> WhileLoopOp:
        self._pop("IDENT", "while")
        cond = self._parse_condition()
        body_ops = self._parse_stmt_or_block()
        return WhileLoopOp(condition=cond, body_ops=tuple(body_ops))


def parse_openqasm(source: str, name: str = "CircuitExample") -> QuantumProgramIR:
    """Parse OpenQASM 2.0 or 3.0 source into `QuantumProgramIR`."""
    tokens = _tokenize(source)
    return _QASMParser(tokens, name=name).parse()


def emit_openqasm3(ir: QuantumProgramIR) -> str:
    """Emit standard OpenQASM 3.0 from a `QuantumProgramIR`."""
    qreg = "q"
    while qreg in ir.classical_vars:
        qreg += "_"
    lines = ["OPENQASM 3.0;", 'include "stdgates.inc";', f"qubit[{ir.num_qubits}] {qreg};"]
    for cvar in ir.classical_vars:
        lines.append(f"bit {cvar};")

    gate_to_qasm = {
        "X": "x",
        "Y": "y",
        "Z": "z",
        "H": "h",
        "S": "s",
        "T": "t",
        "CNOT": "cx",
        "SWAP": "swap",
        "TOFF": "ccx",
    }

    def _emit_ops(ops: tuple[Op, ...], indent: str) -> None:
        for op in ops:
            if isinstance(op, GateOp):
                args = ", ".join(f"{qreg}[{w}]" for w in op.wires)
                lines.append(f"{indent}{gate_to_qasm[op.gate]} {args};")
            elif isinstance(op, MeasureOp):
                lines.append(f"{indent}{op.cvar} = measure {qreg}[{op.wire}];")
            elif isinstance(op, ResetOp):
                target = f"{qreg}[{op.wire}]" if op.wire is not None else qreg
                lines.append(f"{indent}reset {target};")
            elif isinstance(op, IfBranchOp):
                lines.append(f"{indent}if ({op.condition.to_qasm()}) {{")
                _emit_ops(op.then_ops, indent + "  ")
                if op.else_ops:
                    lines.append(f"{indent}}} else {{")
                    _emit_ops(op.else_ops, indent + "  ")
                lines.append(f"{indent}}}")
            elif isinstance(op, WhileLoopOp):
                lines.append(f"{indent}while ({op.condition.to_qasm()}) {{")
                _emit_ops(op.body_ops, indent + "  ")
                lines.append(f"{indent}}}")

    _emit_ops(ir.ops, "")
    return "\n".join(lines) + "\n"
