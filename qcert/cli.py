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
import platform
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

from qcert.analysis.tail_sim import (
    benchmark_correlated_bit,
    benchmark_equal_mean_circuits,
    geometric_rus_tail_report,
)
from qcert.backends.lean4 import emit_lean4
from qcert.extractors.lean4_parser import (
    extract_circuits_from_lean,
    format_discovery_report_json,
    inspect_deepmind_discoveries,
)
from qcert.frontends.openqasm import emit_openqasm3, parse_openqasm
from qcert.verifier.runner import VerificationCertificate, resolve_docker_image, verify_lean_file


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
    if args.discoveries:
        if args.repo is None or args.input is not None:
            print("Use extract --discoveries --repo PATH without a Lean file.", file=sys.stderr)
            return 2
        try:
            reports = inspect_deepmind_discoveries(args.repo)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"Could not inspect discoveries: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(
            [json.loads(format_discovery_report_json(report)) for report in reports],
            indent=2,
            ensure_ascii=False,
        ))
        return 0
    if args.input is None or args.repo is not None:
        print("Use extract FILE or extract --discoveries --repo PATH.", file=sys.stderr)
        return 2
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
    use_docker = args.docker or args.docker_image is not None
    if args.mode == "local" and use_docker:
        cert = VerificationCertificate(
            lean_file=str(Path(args.lean_file).absolute()),
            expected_targets=list(dict.fromkeys(args.target)),
            status="INVALID_INPUT",
            reason_code="INVALID_INPUT",
            exit_code=2,
            stderr="--mode local cannot be combined with --docker or --docker-image",
        )
    else:
        docker_image = resolve_docker_image(args.docker_image) if use_docker else None
        mode = "sandbox" if use_docker else args.mode
        mode = mode or ("sandbox" if platform.system() == "Linux" else "local")
        cert = verify_lean_file(
            Path(args.lean_file), Path(args.repo), mode=mode,
            require_sandbox=use_docker or args.require_sandbox,
            docker_image=docker_image, expected_targets=args.target,
            allow_empty_targets=args.allow_empty_targets,
        )
    data = json.dumps(cert.to_dict(), indent=2)
    if args.cert:
        try:
            destination = Path(args.cert)
            source = Path(args.lean_file)
            if destination.resolve().is_relative_to(Path(args.repo).resolve()):
                raise ValueError("The certificate path points into the reference checkout")
            if source.exists() and destination.exists() and destination.samefile(source):
                raise ValueError("The certificate path points to the Lean input")
            destination.write_text(data + "\n", encoding="utf-8")
        except (OSError, ValueError) as exc:
            print(f"Could not write certificate: {exc}", file=sys.stderr)
            return 2
    print(data)
    if cert.exit_code:
        diagnostics = "\n".join(part.strip() for part in (cert.stdout, cert.stderr) if part.strip())
        if diagnostics:
            print(diagnostics, file=sys.stderr)
    return cert.exit_code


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
    p_ex.add_argument("input", nargs="?", help="Input .lean file")
    p_ex.add_argument("--json", action="store_true", help="Emit JSON audit + OpenQASM 3")
    p_ex.add_argument("--discoveries", action="store_true", help="Inspect pinned DeepMind discoveries")
    p_ex.add_argument("--repo", type=Path, help="Reference checkout for --discoveries")
    p_ex.set_defaults(func=_cmd_extract)

    p_vf = sub.add_parser("verify", help="Verify a Lean 4 file with kernel + axiom audit.")
    p_vf.add_argument("lean_file", help="Lean 4 file to verify")
    p_vf.add_argument("--repo", required=True, help="Path to formal-quantum-computation checkout")
    p_vf.add_argument("--mode", choices=("local", "sandbox"),
                      help="Defaults to sandbox on Linux and local elsewhere")
    p_vf.add_argument("--require-sandbox", action="store_true", help="Require sandboxed kernel replay")
    p_vf.add_argument("--docker", action="store_true",
                      help="Run sandboxed Linux bwrap kernel replay via Docker image")
    p_vf.add_argument("--docker-image", help="Use this Linux bubblewrap image for kernel replay")
    p_vf.add_argument("--target", action="append", default=[], help="Require a local declaration")
    p_vf.add_argument("--allow-empty-targets", action="store_true", help="Allow zero audited targets")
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
