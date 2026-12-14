"""Command-line interface for `qcert`.

Commands:
- `qcert transpile <input.qasm> [-o out.lean] [--namespace Name]`
- `qcert extract <input.lean> [--json]`
- `qcert verify <file.lean> --repo <path/to/formal-quantum-computation> [--cert out.json]`
- `qcert demo [rus|equal-mean|correlated]`
- `qcert decide --input candidates.json --budget B --alpha A [--sweep]`
- `qcert compare --family [brs|msd] --budget B --alpha A`
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path

from qcert import __version__
from qcert.analysis.decision import (
    MASS_FIELDS,
    UNKNOWN_INTERVAL,
    CandidateEvaluation,
    select_candidate,
)
from qcert.analysis.tail_sim import (
    benchmark_correlated_bit,
    benchmark_equal_mean_circuits,
    bocharov_fallback_distribution,
    certified_discrete_chernoff,
    certified_geometric_chernoff,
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

_SWEEP_BUDGETS = (0, 1, 2, 4, 8, 10, 16, 32, 64, 128)
_SWEEP_ALPHAS = tuple(Fraction(n, 100) for n in (1, 5, 10, 30))
_BRS_DETERMINISTIC_COST = 10
_MSD_SUCCESS = Fraction(13, 16)
_MSD_CONTROL_COSTS = ((0, 0), (1, 1), (2, 2), (4, 4))


def _read_input_file(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Could not read {path}: {exc}", file=sys.stderr)
        return None


def _cmd_transpile(args: argparse.Namespace) -> int:
    src = _read_input_file(args.input)
    if src is None:
        return 2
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
    src = _read_input_file(args.input)
    if src is None:
        return 2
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
    try:
        if mode != "rus" and args.cost_per_attempt is not None:
            raise ValueError("--cost-per-attempt is only supported for the 'rus' demo")
        if mode == "equal-mean":
            ra, rb = benchmark_equal_mean_circuits(budget=args.budget)
            print(json.dumps({"circuit_A": ra.to_dict(), "circuit_B": rb.to_dict()}, indent=2))
        elif mode == "correlated":
            rc = benchmark_correlated_bit(budget=args.budget)
            print(json.dumps(rc.to_dict(), indent=2))
        elif mode == "rus":
            # Paetznick-Svore RUS: p = 5/8, 2 T-gates per attempt (or 1 attempt unit when cost=1)
            cost_per_attempt = 2 if args.cost_per_attempt is None else args.cost_per_attempt
            report = geometric_rus_tail_report(
                name="Paetznick_Svore_RUS_5_8",
                success_prob=Fraction(5, 8),
                cost_per_attempt=cost_per_attempt,
                budget=args.budget,
            )
            print(json.dumps(report, indent=2))
        else:
            print(f"Unknown demo scenario: {mode}", file=sys.stderr)
            return 2
    except ValueError as exc:
        print(f"Invalid demo parameters: {exc}", file=sys.stderr)
        return 2
    return 0


def _read_fraction(value: object) -> Fraction:
    if not isinstance(value, (str, Fraction)) and type(value) is not int:
        raise ValueError("expected an integer, decimal or rational string")
    try:
        return Fraction(value)
    except ZeroDivisionError as exc:
        raise ValueError(f"invalid rational {value!r}") from exc


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON object key")
    return result


def _read_distribution(value: object) -> dict[int, Fraction]:
    if not isinstance(value, dict):
        raise TypeError("distribution must map integer costs to masses")
    dist = {int(cost): _read_fraction(mass) for cost, mass in value.items()}
    if len(dist) != len(value):
        raise ValueError("distribution contains duplicate integer costs")
    return dist


def _read_candidate(
    record: dict[str, object],
    budget: int,
    default_certificate_budget: int,
    enclosing_budget: int | None = None,
) -> CandidateEvaluation:
    fields = dict(record)
    if "distribution" in fields:
        if "budget" in fields or "certificate_budget" in fields:
            raise ValueError(
                "distribution candidates do not accept a fixed budget or certificate_budget field"
            )
        dist = _read_distribution(fields.pop("distribution"))
        if "abort_distribution" in fields:
            fields["abort_dist"] = _read_distribution(fields.pop("abort_distribution"))
        for name in ("input_trace", "nonterm_mass", "omitted_moment_upper"):
            if name in fields and fields[name] is not None:
                fields[name] = _read_fraction(fields[name])
        return CandidateEvaluation.from_distributions(terminating_dist=dist, budget=budget, **fields)

    has_candidate_budget = "budget" in fields
    candidate_budget = fields.pop("budget", None)
    if has_candidate_budget and (type(candidate_budget) is not int or candidate_budget < 0):
        raise ValueError("certificate budget must be a nonnegative integer")

    explicit_cert_budget = fields.pop("certificate_budget", None)
    if explicit_cert_budget is not None and (
        type(explicit_cert_budget) is not int or explicit_cert_budget < 0
    ):
        raise ValueError("certificate_budget must be a nonnegative integer or null")

    if (
        candidate_budget is not None
        and explicit_cert_budget is not None
        and candidate_budget != explicit_cert_budget
    ):
        raise ValueError(
            f"conflicting candidate budget ({candidate_budget}) and certificate_budget ({explicit_cert_budget})"
        )

    declared_budget = explicit_cert_budget if explicit_cert_budget is not None else candidate_budget
    if declared_budget is not None:
        if enclosing_budget is not None and declared_budget != enclosing_budget:
            raise ValueError(
                f"conflicting top-level budget ({enclosing_budget}) and candidate budget ({declared_budget})"
            )
        certificate_budget = declared_budget
    elif enclosing_budget is not None:
        certificate_budget = enclosing_budget
    else:
        certificate_budget = default_certificate_budget

    for name in ("expected_cost", "tail_prob"):
        bounds = fields.get(name)
        if bounds is None:
            fields[name] = UNKNOWN_INTERVAL
        elif isinstance(bounds, list):
            if len(bounds) != 2:
                raise ValueError(f"{name} interval must contain exactly two bounds")
            lo, hi = bounds
            fields[name] = (_read_fraction(lo), None if hi is None else _read_fraction(hi))
        else:
            fields[name] = _read_fraction(bounds)
    for name in MASS_FIELDS:
        if name in fields:
            fields[name] = _read_fraction(fields[name])
    if certificate_budget != budget:
        fields["tail_prob"] = UNKNOWN_INTERVAL
    fields["certificate_budget"] = certificate_budget
    return CandidateEvaluation(**fields)


def _cmd_decide(args: argparse.Namespace) -> int:
    try:
        alpha = _read_fraction(args.alpha)
        with Path(args.input).open(encoding="utf-8") as source:
            data = json.load(
                source, parse_float=_read_fraction, parse_constant=_read_fraction,
                object_pairs_hook=_unique_object,
            )
        enclosing_budget: int | None = None
        if isinstance(data, dict):
            extra_keys = set(data) - {"candidates", "budget"}
            if extra_keys:
                raise ValueError(f"unsupported top-level keys in candidate input: {sorted(extra_keys)}")
            if "budget" in data:
                raw_top_budget = data["budget"]
                if type(raw_top_budget) is not int or raw_top_budget < 0:
                    raise ValueError("top-level budget must be a nonnegative integer")
                enclosing_budget = raw_top_budget
            records = data["candidates"]
        else:
            records = data
        if not isinstance(records, list) or any(not isinstance(r, dict) for r in records):
            raise ValueError("input must contain an array of candidate objects")

        def evaluate(budget: int, alphas: tuple[Fraction, ...]) -> list[dict[str, object]]:
            candidates = [
                _read_candidate(record, budget, args.budget, enclosing_budget=enclosing_budget)
                for record in records
            ]
            return [
                select_candidate(
                    candidates,
                    budget=budget,
                    alpha=a,
                    allow_unmatched_input_trace=args.allow_unmatched_input_trace,
                )
                for a in alphas
            ]

        report, = evaluate(args.budget, (alpha,))
        if args.sweep:
            report["sweep"] = [
                result for budget in _SWEEP_BUDGETS for result in evaluate(budget, _SWEEP_ALPHAS)
            ]
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"Could not evaluate candidates: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


def _brs_candidates(budget: int) -> list[CandidateEvaluation]:
    laws = {"detSynth": {_BRS_DETERMINISTIC_COST: Fraction(1)}}
    laws.update({f"brs_K{k}": bocharov_fallback_distribution(k) for k in range(5)})
    return [
        CandidateEvaluation.from_distributions(
            candidate_id, dist, budget,
            cert_metadata=asdict(certified_discrete_chernoff(dist, budget)),
        )
        for candidate_id, dist in laws.items()
    ]


def _msd_candidate(branch_cost: int, loop_guard_cost: int, budget: int) -> CandidateEvaluation:
    # This stage uses qWhile without qIf. Each entered iteration charges its guard once.
    cost = 4 + loop_guard_cost
    p = _MSD_SUCCESS
    witness = certified_geometric_chernoff(p, cost, budget)
    return CandidateEvaluation(
        "msd_stage", Fraction(cost) / p, (1 - p) ** (budget // cost),
        Fraction(1), Fraction(1),
        cert_metadata={
            **asdict(witness),
            "branch_cost": branch_cost,
            "loop_guard_cost": loop_guard_cost,
        },
        certificate_budget=budget,
    )


def _cmd_compare(args: argparse.Namespace) -> int:
    try:
        alpha = _read_fraction(args.alpha)
        if args.family == "brs":
            report = select_candidate(_brs_candidates(args.budget), budget=args.budget, alpha=alpha)
        else:
            report = {
                "control_cost_sweep": [
                    {
                        "branch_cost": bc,
                        "loop_guard_cost": lg,
                        **select_candidate(
                            [_msd_candidate(bc, lg, args.budget)], budget=args.budget, alpha=alpha,
                        ),
                    }
                    for bc, lg in _MSD_CONTROL_COSTS
                ],
            }
    except ValueError as exc:
        print(f"Could not compare candidates: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"family": args.family, **report}, indent=2, sort_keys=True, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="qcert",
        description="OpenQASM 3 / Qiskit / Cirq <-> DeepMind Lean 4 compiler & verifier.",
    )
    p.add_argument("--version", action="version", version=f"qcert {__version__}")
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
    p_dm.add_argument(
        "--cost-per-attempt", type=int, default=None,
        help="Cost per RUS attempt (rus demo only; defaults to 2)",
    )
    p_dm.set_defaults(func=_cmd_demo)

    p_dc = sub.add_parser(
        "decide", help="Select a candidate by expected cost subject to a tail-exceedance bound.",
        description="Read a candidate array or an object with a candidates array (and optional "
        "top-level certificate budget). Supply caller-asserted expected_cost, tail_prob, and a "
        "mass ledger, or supply a distribution of terminating cost atoms with optional "
        "abort_distribution and input_trace. Externally supplied bounds are caller assertions "
        "unless backed by verified Lean proof provenance.",
    )
    p_dc.add_argument("--input", required=True, help="Candidate JSON file")
    p_dc.add_argument(
        "--sweep", action="store_true",
        help="Include the standard B/alpha evaluation grid. A supplied tail certificate applies "
        "only at its declared budget (defaulting to --budget when omitted).",
    )
    p_dc.add_argument(
        "--allow-unmatched-input-trace", action="store_true",
        help="Explicitly allow comparing unnormalized candidates with different input_trace values.",
    )
    p_dc.set_defaults(func=_cmd_decide)

    p_cp = sub.add_parser("compare", help="Evaluate the BRS or MSD reference cost models.")
    p_cp.add_argument("--family", choices=("brs", "msd"), required=True)
    p_cp.set_defaults(func=_cmd_compare)

    for command in (p_dc, p_cp):
        command.add_argument("--budget", type=int, required=True, help="Nonnegative cost budget")
        command.add_argument("--alpha", required=True, help="Risk tolerance, e.g. 0.05 or 1/20")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
