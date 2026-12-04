"""Render a qcert verification receipt for CI without upgrading its trust level."""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from qcert.verifier import runner

_VERIFIED = "Verified by Lean 4 Kernel (qcert)"
_AUDIT = "Elaboration Audit Only (Non-Authoritative)"
_FAILED = "Verification Failed"
_ERROR = "Error / Missing Receipt"
_STATUS_EXIT_CODES = {"VERIFIED": 0, "FAILED": 1, "AXIOM_VIOLATION": 1}
_MALFORMED_RECEIPT = ("MALFORMED_RECEIPT", "The verifier receipt is malformed.")
_SUMMARY_FIELDS = (
    "status",
    "reason_code",
    "exit_code",
    "trust_level",
    "authoritative",
    "sandboxed",
    "input_sha256",
    "export_sha256",
    "deepmind_repo_commit",
    "audited_targets",
    "kernel_replayed_roots",
    "inventory_only_private_roots",
    "local_axioms",
    "disallowed_axioms",
    "elapsed_seconds",
)
_OUTPUT_FIELDS = (
    "status", "reason_code", "exit_code", "trust_level", "authoritative",
    "input_sha256", "export_sha256",
)


def _receipt_error(
    cert: Mapping[str, object] | None, verifier_exit_code: int | None
) -> tuple[str, str] | None:
    if cert is None:
        return "MISSING_RECEIPT", "The verifier receipt is missing."
    if not isinstance(cert, Mapping):
        return _MALFORMED_RECEIPT
    status, code = cert.get("status"), cert.get("exit_code")
    if not isinstance(status, str) or not status or type(code) is not int:
        return _MALFORMED_RECEIPT
    if verifier_exit_code is not None and code != verifier_exit_code:
        return (
            "EXIT_CODE_MISMATCH",
            f"Verifier exit code {verifier_exit_code} disagrees with receipt exit code {code}.",
        )
    if code != _STATUS_EXIT_CODES.get(status, 2):
        return _MALFORMED_RECEIPT
    if cert.get("authoritative") is True:
        try:
            runner.assert_authoritative_receipt(cert)
        except ValueError:
            return "MALFORMED_RECEIPT", "The authoritative receipt failed the trust check."
    return None


def _is_web_url(url: str) -> bool:
    if re.search(r"[\x00-\x20\x7f\ud800-\udfff\ufffe\uffff]", url):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme in ("https", "http") and bool(parsed.hostname)
    except ValueError:
        return False


def render_badge_svg(
    cert_dict: Mapping[str, object] | None,
    *,
    verifier_exit_code: int | None = None,
    link_url: str | None = None,
) -> str:
    """Render the badge, with green reserved for successful authoritative replay."""
    color, foreground, label = "#6e7781", "#ffffff", _ERROR
    if cert_dict is not None and _receipt_error(cert_dict, verifier_exit_code) is None:
        if cert_dict["status"] == "VERIFIED":
            if cert_dict.get("authoritative") is True:
                roots = cert_dict.get("kernel_replayed_roots")
                count = len(roots) if isinstance(roots, (list, tuple)) else 0
                roots_label = "root" if count == 1 else "roots"
                label = f"{_VERIFIED} · {count} replayed {roots_label}"
                color, foreground = "#2da44e", "#0d1117"
            else:
                color, foreground, label = "#bf8700", "#0d1117", _AUDIT
        elif cert_dict["exit_code"] == 1:
            color, foreground, label = "#cf222e", "#ffffff", _FAILED

    width = str(20 + 8 * len(label))
    svg = ET.Element("svg", {
        "xmlns": "http://www.w3.org/2000/svg", "width": width, "height": "24",
        "role": "img", "aria-label": label,
    })
    ET.SubElement(svg, "title").text = label
    parent = svg
    if link_url and _is_web_url(link_url):
        parent = ET.SubElement(svg, "a", {"href": link_url, "target": "_blank"})
    ET.SubElement(parent, "rect", {"width": width, "height": "24", "rx": "4", "fill": color})
    ET.SubElement(parent, "text", {
        "x": "50%", "y": "16", "text-anchor": "middle", "fill": foreground,
        "font-family": "monospace", "font-size": "12",
    }).text = label
    return ET.tostring(svg, encoding="unicode") + "\n"


def _single_line(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return re.sub(r"[\x00-\x1f\x7f\ud800-\udfff]", lambda m: ascii(m[0])[1:-1], str(value))


def _markdown_cell(value: object) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(_markdown_literal(item) for item in value) or "(none)"
    if value is None:
        return "—"
    return _markdown_literal(value)


def _markdown_literal(value: object) -> str:
    text = _single_line(value).replace("|", r"\|")
    fence = "`" * (1 + max(map(len, re.findall(r"`+", text)), default=0))
    if text.startswith(("`", " ")) or text.endswith(("`", " ")):
        text = f" {text} "
    return f"{fence}{text}{fence}" if text else "—"


def render_pr_summary_md(
    cert_dict: Mapping[str, object] | None, *, verifier_exit_code: int | None = None
) -> str:
    """Render a GitHub step summary with separate replay and inventory coverage."""
    error = _receipt_error(cert_dict, verifier_exit_code)
    lines = ["## qcert verification", ""]
    fields = cert_dict if isinstance(cert_dict, Mapping) else {}
    if error:
        lines.extend((f"**{_ERROR}.** {error[1]}", ""))
    elif fields["exit_code"] == 2:
        lines.extend((f"**{_ERROR}.** The verifier reported an error.", ""))

    lines.extend(("| Field | Value |", "| --- | --- |"))
    for key in _SUMMARY_FIELDS:
        value = fields.get(key)
        if key == "exit_code" and value is None:
            value = verifier_exit_code
        lines.append(f"| `{key}` | {_markdown_cell(value)} |")
    return "\n".join(lines) + "\n\n"


def _read_receipt(path: Path) -> Mapping[str, object] | None:
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_artifact(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _github_outputs(cert: Mapping[str, object] | None, args: argparse.Namespace) -> str:
    error = _receipt_error(cert, args.exit_code)
    fields = dict(cert) if cert is not None and error is None else {}
    if error is not None:
        fields.update(status="ERROR", reason_code=error[0], exit_code=2, authoritative=False)
    if args.exit_code is not None:
        fields["exit_code"] = args.exit_code
    lines = [f"{key.replace('_', '-')}={_single_line(fields.get(key))}" for key in _OUTPUT_FIELDS]
    lines.extend((
        f"cert-path={_single_line(args.cert)}",
        f"badge-path={_single_line(args.badge_out)}",
        f"summary-path={_single_line(args.summary_out)}",
    ))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--exit-code", type=int)
    parser.add_argument("--badge-out", type=Path)
    parser.add_argument("--badge-url")
    parser.add_argument("--summary-out", type=Path)
    parser.add_argument("--github-step-summary", type=Path)
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args(argv)

    cert = _read_receipt(args.cert)
    summary = render_pr_summary_md(cert, verifier_exit_code=args.exit_code)
    if args.badge_out is not None:
        badge = render_badge_svg(cert, verifier_exit_code=args.exit_code, link_url=args.badge_url)
        _write_artifact(args.badge_out, badge)
    if args.summary_out is not None:
        _write_artifact(args.summary_out, summary)
    if args.github_step_summary is not None:
        with args.github_step_summary.open("a", encoding="utf-8") as handle:
            handle.write("\n" + summary)
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.write(_github_outputs(cert, args))
    if not (args.badge_out or args.summary_out or args.github_step_summary or args.github_output):
        print(summary, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
