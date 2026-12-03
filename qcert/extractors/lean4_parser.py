"""Bounded static Lean circuit extraction and pinned discovery source inspection."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, cast

from qcert.ir import GATE_ARITY, GateOp, PrimitiveGateName, QuantumProgramIR


class UnsupportedCircuitSyntaxError(ValueError):
    """A circuit definition is outside the supported static grammar."""


_IDENT = r"(?:[^\W\d][\w']*|«[^»\n]+»)"
_LEXER = re.compile(
    rf"(?P<comment>--[^\n]*|/-)|(?P<space>\s+)"
    r"""|(?P<literal>r(?P<hashes>\#*)".*?"(?P=hashes)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\\n])')"""
    rf"|(?P<ident>{_IDENT}(?:\.{_IDENT})*)|(?P<nat>[0-9]+)"
    r"|(?P<symbol>;;ᶜ|;;c(?![\w'])|:=|@\[|#[^\W\d]\w*|.)",
    re.DOTALL,
)
_BLOCK_DELIMITER = re.compile(r"/-|-/")


def _lex(source: str) -> Iterator[tuple[str, int, int]]:
    """Yield token kinds and source spans, including layout and comments."""
    offset = 0
    while offset < len(source):
        match = _LEXER.match(source, offset)
        assert match is not None and match.lastgroup is not None
        start, offset = match.span()
        if match.group() == "/-":
            depth = 1
            while depth:
                marker = _BLOCK_DELIMITER.search(source, offset)
                if marker is None:
                    line = source.count("\n", 0, start) + 1
                    raise UnsupportedCircuitSyntaxError(
                        f"Unclosed Lean comment at line {line}"
                    )
                depth += 1 if marker.group() == "/-" else -1
                offset = marker.end()
        yield match.lastgroup, start, offset


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str
    line: int
    column: int


def _tokenize(source: str) -> list[_Token]:
    tokens = []
    line, line_start = 1, 0
    for kind, start, end in _lex(source):
        if kind not in {"space", "comment"}:
            tokens.append(_Token(kind, source[start:end], line, start - line_start))
        newlines = source.count("\n", start, end)
        if newlines:
            line += newlines
            line_start = source.rfind("\n", start, end) + 1
    tokens.append(_Token("eof", "", line, len(source) - line_start))
    return tokens


_CLOSERS = {"(": ")", "[": "]", "{": "}", "⟨": "⟩", "@[": "]"}
_CLOSE_TOKENS = set(_CLOSERS.values())
_MODIFIERS = {"public", "private", "protected", "noncomputable", "unsafe", "partial"}
_COMMANDS = {
    "#check",
    "#eval",
    "#guard",
    "#guard_msgs",
    "#print",
    "#reduce",
    "#synth",
    "abbrev",
    "attribute",
    "axiom",
    "builtin_initialize",
    "class",
    "def",
    "deriving",
    "end",
    "example",
    "export",
    "include",
    "infix",
    "infixl",
    "infixr",
    "inductive",
    "initialize",
    "instance",
    "lemma",
    "macro",
    "macro_rules",
    "module",
    "mutual",
    "namespace",
    "notation",
    "omit",
    "open",
    "opaque",
    "postfix",
    "prefix",
    "run_cmd",
    "section",
    "set_option",
    "structure",
    "syntax",
    "theorem",
    "universe",
    "universes",
    "variable",
}


def _commands(tokens: list[_Token]) -> Iterator[tuple[int, int]]:
    """Yield command starts and heads, ignoring nested syntax and command modifiers."""
    closers: list[str] = []
    previous_line = 0
    prefix_start = None
    for index, token in enumerate(tokens[:-1]):
        text = token.text
        if not closers and (token.line > previous_line or prefix_start is not None):
            if text == "@[" or text in _MODIFIERS:
                if prefix_start is None:
                    prefix_start = index
            else:
                if text in _COMMANDS:
                    yield prefix_start if prefix_start is not None else index, index
                prefix_start = None
        if text in _CLOSERS:
            closers.append(_CLOSERS[text])
        elif closers and text == closers[-1]:
            closers.pop()
        previous_line = token.line


class _CircuitParser:
    """Parse one body with a fixed nesting limit and an explicit end token."""

    def __init__(self, tokens: list[_Token], name: str) -> None:
        self.tokens = tokens
        self.name = name
        self.index = 0
        self.ops: list[GateOp] = []

    @property
    def current(self) -> _Token:
        return self.tokens[self.index]

    def error(self, message: str) -> UnsupportedCircuitSyntaxError:
        token = self.current
        return UnsupportedCircuitSyntaxError(
            f"{self.name}, Lean line {token.line}, column {token.column + 1}: {message}"
        )

    def accept(self, text: str) -> bool:
        if self.current.text != text:
            return False
        self.index += 1
        return True

    def expect(self, text: str) -> None:
        if not self.accept(text):
            raise self.error(
                f"Expected {text!r}, got {self.current.text or 'end of body'!r}"
            )

    def parse(self) -> tuple[GateOp, ...]:
        self.expression(0)
        if self.current.kind != "eof":
            raise self.error(f"Unexpected trailing token {self.current.text!r}")
        return tuple(self.ops)

    def expression(self, depth: int) -> None:
        if depth > 128:
            raise self.error("Circuit nesting exceeds 128 levels")
        self.atom(depth)
        while self.accept(";;ᶜ") or self.accept(";;c"):
            self.atom(depth)

    def atom(self, depth: int) -> None:
        if self.accept("("):
            self.expression(depth + 1)
            self.expect(")")
            return
        if self.accept("Circuit.sequence"):
            self.expect("[")
            while not self.accept("]"):
                self.expression(depth + 1)
                if not self.accept(","):
                    self.expect("]")
                    break
            return

        gate = self.current.text.removeprefix("Circuit.")
        if gate not in GATE_ARITY:
            raise self.error(
                f"Expected a supported gate, got {self.current.text or 'end of body'!r}"
            )
        gate = cast(PrimitiveGateName, gate)
        self.index += 1
        wires = []
        for _ in range(GATE_ARITY[gate]):
            if self.current.kind != "nat":
                raise self.error(f"Expected a decimal wire index for {gate}")
            wires.append(int(self.current.text))
            self.index += 1

        # TOFF has three distinctness arguments in Lean. The bounded grammar permits
        # omitting them and recognizes explicit tactic proofs by their '(by' prefix.
        for _ in range({"CNOT": 1, "SWAP": 1, "TOFF": 3}.get(gate, 0)):
            if self.current.text != "(" or self.tokens[self.index + 1].text != "by":
                break
            self.proof()
        self.ops.append(GateOp(gate, tuple(wires)))

    def proof(self) -> None:
        self.index += 2  # '(by'
        if self.current.text == ")":
            raise self.error("Expected tactics after 'by'")
        closers = [")"]
        while closers:
            text = self.current.text
            if self.current.kind == "eof":
                raise self.error("Unclosed parenthesized proof")
            if text in _CLOSERS:
                closers.append(_CLOSERS[text])
            elif text in _CLOSE_TOKENS:
                if text != closers[-1]:
                    raise self.error(f"Mismatched proof delimiter {text!r}")
                closers.pop()
            self.index += 1


def extract_circuits_from_lean(source: str) -> list[QuantumProgramIR]:
    """Extract literal top-level 'def name : Circuit n := body' definitions in order."""
    tokens = _tokenize(source)
    commands = list(_commands(tokens))
    results = []
    for i, (start, head) in enumerate(commands):
        header = tokens[head : head + 6]
        if len(header) != 6:
            continue
        keyword, name, colon, type_name, width, assignment = header
        if (
            keyword.text != "def"
            or name.kind != "ident"
            or colon.text != ":"
            or type_name.text != "Circuit"
            or width.kind != "nat"
            or assignment.text != ":="
        ):
            continue
        end = len(tokens) - 1
        for j in range(i + 1, len(commands)):
            next_start, _ = commands[j]
            if tokens[next_start].column <= tokens[start].column:
                end = next_start
                break
        boundary = tokens[end]
        body = tokens[head + 6 : end] + [
            _Token("eof", "", boundary.line, boundary.column)
        ]
        parser = _CircuitParser(body, name.text)
        try:
            ops = parser.parse()
            results.append(
                QuantumProgramIR(
                    name.text, int(width.text), ops=ops, source_format="lean4-deepmind"
                )
            )
        except UnsupportedCircuitSyntaxError:
            raise
        except ValueError as exc:
            raise parser.error(str(exc)) from exc
    return results


DEEPMIND_DISCOVERIES_COMMIT = "a88de8ff65d78af564b2373088ca369dc95f6547"
ARCSIN_BLOB_PATH = "QuantumComputationDiscoveries/Primitives/Arcsin.lean"
GROVER_FIND_ANY_BLOB_PATH = (
    "QuantumComputationDiscoveries/Algorithms/GroverFindAny.lean"
)

Relation = Literal["=", "<=", ">=", "asymptotic_le"]


@dataclass(frozen=True)
class DiscoveryMetric:
    name: str
    value: int | str
    units: str
    relation: Relation
    evidence_lines: tuple[int, ...]


@dataclass(frozen=True)
class DiscoveryProvenanceReport:
    commit_sha: str
    blob_path: str
    declarations: tuple[str, ...]
    parameters: dict[str, int | float | str]
    hypotheses: tuple[str, ...]
    metrics: tuple[DiscoveryMetric, ...]
    provenance: Literal["source-inspected"] = field(
        default="source-inspected", init=False
    )
    exact_gate_list: None = field(default=None, init=False)


def _without_comments(source: str) -> str:
    """Blank comments while retaining evidence offsets and line numbers."""
    parts = []
    previous = 0
    for kind, start, end in _lex(source):
        if kind == "comment":
            parts.extend(
                (source[previous:start], re.sub(r"[^\r\n]", " ", source[start:end]))
            )
            previous = end
    return "".join(parts) + source[previous:]


def _evidence(source: str, pattern: str) -> re.Match[str]:
    match = re.search(pattern, source, re.MULTILINE)
    if match is None:
        raise ValueError(
            f"Unsupported discovery source; missing evidence for {pattern!r}"
        )
    return match


def _lines(*matches: re.Match[str]) -> tuple[int, ...]:
    lines = set()
    for match in matches:
        first = match.string.count("\n", 0, match.start()) + 1
        last = match.string.count("\n", 0, match.end()) + 1
        lines.update(range(first, last + 1))
    return tuple(sorted(lines))


def _relation(operator: str) -> Relation:
    return cast(Relation, {"≤": "<=", "<=": "<=", "=": "="}[operator])


def _inspect_arcsin(
    source: str, commit: str, declarations: tuple[str, ...]
) -> DiscoveryProvenanceReport:
    precision = _evidence(
        source,
        r"^noncomputable abbrev ArcsinPrec\.k25 : ArcsinPrec where"
        r"\n  k := ([0-9]+)\n  eps := ([0-9.eE+-]+)$",
    )
    ancillas = _evidence(
        source, r"^  have hanc : arcsinAncillasImpl \.k25 = ([0-9]+) := ite_eq_left hb$"
    )
    ancilla_alias = _evidence(
        source,
        r"^def arcsinAncillas \(p : ArcsinPrec\) : ℕ :=\n  arcsinAncillasImpl p$",
    )
    qubit_formula = _evidence(
        source,
        r"^  arcsinTCount p rData rAnc \* \(([0-9]+) \* p\.k \+ arcsinAncillas p\)$",
    )
    resource_bound = _evidence(
        source,
        r"^    \(arcsinProgram p rData rAnc\)\.count PrimitiveGate\.TOFF (≤|<=|=) ([0-9]+) ∧"
        r"\n      arcsinSpacetime p rData rAnc (≤|<=|=) cost$",
    )
    spacetime = _evidence(source, r"^def arcsinK25ConstCost : ℕ := ([0-9]+)$")
    cost_theorem = _evidence(
        source,
        r"^theorem arcsin_k25_const_cost :"
        r"\n    SatisfiesArcsinSpacetimeBound \.k25 arcsinK25ConstCost := by$",
    )
    t_bound = _evidence(
        source,
        r"^  have hT := count_T_k25DynCircuit [^\n]+\n    [^\n]+\n"
        r"  have hmul : [^\n]+\n"
        r"      [^\n]+\.count PrimitiveGate\.T \* \(([0-9]+) \* ([0-9]+) \+ ([0-9]+)\) (≤|<=)\n"
        r"      ([0-9]+) \* \(\1 \* \2 \+ \3\) :=\n    Nat\.mul_le_mul_right _ hT$",
    )

    k, clean_ancillas, data_registers = (
        int(precision[1]),
        int(ancillas[1]),
        int(qubit_formula[1]),
    )
    qubits = data_registers * k + clean_ancillas
    if qubits <= 0 or tuple(map(int, t_bound.groups()[:3])) != (
        data_registers,
        k,
        clean_ancillas,
    ):
        raise ValueError(
            "The Arcsin T bound and logical qubit formula use different registers"
        )
    return DiscoveryProvenanceReport(
        commit_sha=commit,
        blob_path=ARCSIN_BLOB_PATH,
        declarations=declarations,
        parameters={
            "k": k,
            "eps": float(precision[2]),
            "arcsinAncillas": clean_ancillas,
        },
        hypotheses=("ArcsinPrec.k25", "All data and clean ancilla register placements"),
        metrics=(
            DiscoveryMetric(
                "arcsinAncillas",
                clean_ancillas,
                "qubits",
                "=",
                _lines(ancilla_alias, ancillas),
            ),
            DiscoveryMetric(
                "logical_qubits",
                qubits,
                "qubits",
                "=",
                _lines(precision, ancillas, qubit_formula),
            ),
            DiscoveryMetric(
                "TOFF",
                int(resource_bound[2]),
                "gates",
                _relation(resource_bound[1]),
                _lines(resource_bound, cost_theorem),
            ),
            DiscoveryMetric(
                "T", int(t_bound[5]), "gates", _relation(t_bound[4]), _lines(t_bound)
            ),
            DiscoveryMetric(
                "Q*T",
                int(spacetime[1]),
                "qubit*T-gates",
                _relation(resource_bound[3]),
                _lines(qubit_formula, resource_bound, spacetime, cost_theorem),
            ),
        ),
    )


def _inspect_grover(
    source: str, commit: str, declarations: tuple[str, ...]
) -> DiscoveryProvenanceReport:
    average = _evidence(
        source,
        r"^def AvgOracleCostBound [^\n]+\n(?:[^\n]+\n){4}"
        r"    \(∑ S ∈ groverTargetSets n k, \(q S : ℝ\)\) / \(groverTargetSets n k\)\.card ≤ bound$",
    )
    baseline = _evidence(
        source,
        r"^noncomputable def vanillaFindAnyCost \(n m k : ℕ\) : ℝ :=\n  ([^\n]+)$",
    )
    bound = _evidence(
        source,
        r"^theorem groverFindAny_rel_cost \{m k : ℕ\} \(hmk : ([^)]+)\) :"
        r"\n    ∃ n₀ : ℕ, ∀ (n ≥ n₀), (k ≤ 2 \^ n) →"
        r"\n      AvgOracleCostBound k"
        r"\n        \(fun S ↦ CostModel\.ofEmbeddedOracle \(groverParallelMarkingOracle m S\)\)"
        r"\n        \(fun S ↦ groverFindAnyProgram n m k \(groverParallelMarkingOracle m S\)\)"
        r"\n        \((groverFindAnyRelCost m k \* vanillaFindAnyCost n m k)\) :=$",
    )
    return DiscoveryProvenanceReport(
        commit_sha=commit,
        blob_path=GROVER_FIND_ANY_BLOB_PATH,
        declarations=declarations,
        parameters={
            "n": "log2 of the search domain size",
            "m": "parallel marking-oracle slots per round",
            "k": "marked targets",
            "vanillaFindAnyCost": baseline[1],
        },
        hypotheses=(bound[1], bound[2], bound[3]),
        metrics=(
            DiscoveryMetric(
                "expected_parallel_oracle_rounds",
                bound[4],
                "parallel oracle rounds",
                "asymptotic_le",
                _lines(average, baseline, bound),
            ),
        ),
    )


_DISCOVERY_INSPECTORS = {
    ARCSIN_BLOB_PATH: _inspect_arcsin,
    GROVER_FIND_ANY_BLOB_PATH: _inspect_grover,
}


def _git(repo: str | Path, *args: str) -> str:
    return subprocess.run(
        ["git", "--no-optional-locks", "--no-replace-objects", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


def _inspect_pinned_blob(
    repo: str | Path, commit: str, blob_path: str
) -> DiscoveryProvenanceReport:
    inspector = _DISCOVERY_INSPECTORS.get(blob_path)
    if inspector is None:
        raise ValueError(f"Unsupported discovery blob path: {blob_path!r}")
    source = _without_comments(_git(repo, "show", f"{commit}:{blob_path}"))
    declarations = tuple(
        re.findall(
            rf"^(?:noncomputable )?(?:abbrev|def|inductive|structure|theorem) ({_IDENT}(?:\.{_IDENT})*)",
            source,
            re.MULTILINE,
        )
    )
    return inspector(source, commit, declarations)


def inspect_discovery_blob(
    repo: str | Path,
    blob_path: str,
    ref: str = DEEPMIND_DISCOVERIES_COMMIT,
) -> DiscoveryProvenanceReport:
    """Resolve a commit and inspect the supported Lean blob at that revision."""
    commit = _git(
        repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"
    ).strip()
    return _inspect_pinned_blob(repo, commit, blob_path)


def inspect_deepmind_discoveries(
    repo: str | Path,
    ref: str = DEEPMIND_DISCOVERIES_COMMIT,
) -> list[DiscoveryProvenanceReport]:
    """Inspect both discovery specifications against the same resolved commit."""
    commit = _git(
        repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"
    ).strip()
    return [_inspect_pinned_blob(repo, commit, path) for path in _DISCOVERY_INSPECTORS]


def format_discovery_report_json(report: DiscoveryProvenanceReport) -> str:
    """Serialize a source-inspection report for display or downstream use."""
    return json.dumps(asdict(report), ensure_ascii=False, indent=2)
