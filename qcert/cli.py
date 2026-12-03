"""Command-line interface for `qcert`.

Commands:
- `qcert transpile <input.qasm> [-o out.lean] [--namespace Name]`
- `qcert extract <input.lean> [--json]`
- `qcert verify <file.lean> --repo <path/to/formal-quantum-computation> [--cert out.json]`
- `qcert demo [rus|equal-mean|correlated]`
"""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from pathlib import Path

from qcert.analysis.tail_sim import (
    benchmark_correlated_bit,
    benchmark_equal_mean_circuits,
    geometric_rus_tail_report,
)
from qcert.backends.lean4 import emit_lean4
from qcert.extractors.lean4_parser import extract_circuits_from_lean
from qcert.frontends.openqasm import emit_openqasm3, parse_openqasm
from qcert.verifier.runner import verify_lean_file


def _cmd_transpile(args: argparse.Namespace) -> int:
    src = Path(args.input).read_text(encoding="utf-8")
    name = args.namespace or Path(args.input).stem
    ir = parse_openqasm(src, name=name)
    lean_code = emit_lean4(ir, namespace=name)
    if args.output:
        Path(args.output).write_text(lean_code, encoding="utf-8")
        summary = ir.summarize()
        print(
            f"Transpiled {args.input} -> {args.output} "
            f"(qubits={summary.num_qubits}, T={summary.t_count}, TOFF={summary.toffoli_count}, "
            f"dynamic={summary.has_dynamic_control}, loops={summary.has_loops})"
        )
    else:
        sys.stdout.write(lean_code)
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    src = Path(args.input).read_text(encoding="utf-8")
    circuits = extract_circuits_from_lean(src)
    if not circuits:
        print(f"No `Circuit n` definitions found in {args.input}", file=sys.stderr)
        return 1
    if args.json:
        payload = []
        for ir in circuits:
            s = ir.summarize()
            payload.append(
                {
                    "name": ir.name,
                    "num_qubits": s.num_qubits,
                    "total_gates": s.total_gates,
                    "gate_counts": s.gate_counts,
                    "t_count": s.t_count,
                    "toffoli_count": s.toffoli_count,
                    "spacetime_volume_qt": s.spacetime_volume_qt,
                    "openqasm3": emit_openqasm3(ir),
                }
            )
        print(json.dumps(payload, indent=2))
    else:
        for ir in circuits:
            s = ir.summarize()
            print(f"// === Extracted `{ir.name}` (qubits={s.num_qubits}, T={s.t_count}, Q*T={s.spacetime_volume_qt}) ===")
            print(emit_openqasm3(ir))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    cert = verify_lean_file(Path(args.lean_file), Path(args.repo))
    data = cert.to_dict()
    if args.cert:
        Path(args.cert).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(data, indent=2))
    if cert.status != "VERIFIED":
        if cert.stderr:
            print(cert.stderr, file=sys.stderr)
        return 1
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    mode = args.scenario
    if mode == "equal-mean":
        ra, rb = benchmark_equal_mean_circuits(budget=args.budget)
        print(json.dumps({"circuit_A": ra.to_dict(), "circuit_B": rb.to_dict()}, indent=2))
    elif mode == "correlated":
        rc = benchmark_correlated_bit(budget=args.budget)
        print(json.dumps(rc.to_dict(), indent=2))
    elif mode == "rus":
        # Paetznick-Svore RUS: p = 5/8, 2 T-gates per attempt (or 1 attempt unit when cost=1)
        report = geometric_rus_tail_report(
            name="Paetznick_Svore_RUS_5_8",
            success_prob=Fraction(5, 8),
            cost_per_attempt=args.cost_per_attempt,
            budget=args.budget,
        )
        print(json.dumps(report, indent=2))
    else:
        print(f"Unknown demo scenario: {mode}", file=sys.stderr)
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="qcert",
        description="OpenQASM 3 / Qiskit / Cirq <-> DeepMind Lean 4 compiler & verifier.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_tr = sub.add_parser("transpile", help="Lower OpenQASM 2/3 into DeepMind Lean 4.")
    p_tr.add_argument("input", help="Input .qasm file")
    p_tr.add_argument("-o", "--output", help="Output .lean file (stdout if omitted)")
    p_tr.add_argument("--namespace", help="Lean namespace for generated module")
    p_tr.set_defaults(func=_cmd_transpile)

    p_ex = sub.add_parser("extract", help="Extract DeepMind Lean 4 Circuits into OpenQASM 3.")
    p_ex.add_argument("input", help="Input .lean file")
    p_ex.add_argument("--json", action="store_true", help="Emit JSON audit + OpenQASM 3")
    p_ex.set_defaults(func=_cmd_extract)

    p_vf = sub.add_parser("verify", help="Verify a Lean 4 file with kernel + axiom audit.")
    p_vf.add_argument("lean_file", help="Lean 4 file to verify")
    p_vf.add_argument("--repo", required=True, help="Path to formal-quantum-computation checkout")
    p_vf.add_argument("--cert", help="Optional path to write JSON certificate")
    p_vf.set_defaults(func=_cmd_verify)

    p_dm = sub.add_parser("demo", help="Run calibrated tail-risk & Chernoff-MGF demos.")
    p_dm.add_argument("scenario", choices=["equal-mean", "correlated", "rus"], default="rus", nargs="?")
    p_dm.add_argument("--budget", type=int, default=10, help="Gate or attempt budget B")
    p_dm.add_argument("--cost-per-attempt", type=int, default=2, help="Cost per RUS attempt")
    p_dm.set_defaults(func=_cmd_demo)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
