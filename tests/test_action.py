"""Exercise reporting and run the composite action's Bash against real Lean fixtures."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from qcert.reporting import render_badge_svg, render_pr_summary_md
from qcert.verifier.runner import VerificationCertificate, assert_authoritative_receipt

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/qcert-action/action.yml"
WORKFLOW = ROOT / ".github/workflows/action-test.yml"
SVG = "{http://www.w3.org/2000/svg}"
PINNED_REF = "a88de8ff65d78af564b2373088ca369dc95f6547"


@pytest.fixture
def authoritative_cert() -> dict[str, object]:
    return VerificationCertificate(
        lean_file="valid_no_print.lean",
        expected_targets=["arithmetic"],
        status="VERIFIED",
        reason_code="OK",
        exit_code=0,
        trust_level="SANDBOXED_KERNEL_REPLAY",
        authoritative=True,
        sandboxed=True,
        input_sha256="a" * 64,
        export_sha256="b" * 64,
        deepmind_repo_commit=PINNED_REF,
        audited_targets=["arithmetic", "privateInventory"],
        kernel_replayed_roots=["arithmetic"],
        inventory_only_private_roots=["privateInventory"],
        elapsed_seconds=1.25,
    ).to_dict()


def _assert_badge(svg: str, color: str, label: str) -> ET.Element:
    root = ET.fromstring(svg)
    assert root.tag == f"{SVG}svg"
    assert root.find(f".//{SVG}rect").get("fill") == color
    assert label in root.findtext(f".//{SVG}text")
    return root


@pytest.mark.parametrize("exit_code", [None, 0])
def test_authoritative_badge(authoritative_cert: dict[str, object], exit_code: int | None) -> None:
    assert_authoritative_receipt(authoritative_cert)
    _assert_badge(
        render_badge_svg(authoritative_cert, verifier_exit_code=exit_code),
        "#2da44e", "Verified by Lean 4 Kernel (qcert) · 1 replayed root",
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [("sandboxed", False), ("trust_level", "LOCAL_ELABORATION_AUDIT"), ("export_sha256", "")],
)
def test_authoritative_claim_requires_verifier_gate(
    authoritative_cert: dict[str, object], field: str, value: object,
) -> None:
    authoritative_cert[field] = value
    with pytest.raises(ValueError):
        assert_authoritative_receipt(authoritative_cert)
    _assert_badge(render_badge_svg(authoritative_cert), "#6e7781", "Error / Missing Receipt")


def test_local_badge(authoritative_cert: dict[str, object]) -> None:
    local = dict(
        authoritative_cert, authoritative=False, sandboxed=False,
        trust_level="LOCAL_ELABORATION_AUDIT", export_sha256=None, kernel_replayed_roots=[],
    )
    _assert_badge(render_badge_svg(local), "#bf8700", "Elaboration Audit Only (Non-Authoritative)")


@pytest.mark.parametrize("status", ["FAILED", "AXIOM_VIOLATION"])
def test_failed_badge(status: str) -> None:
    _assert_badge(
        render_badge_svg({"status": status, "exit_code": 1}, verifier_exit_code=1),
        "#cf222e", "Verification Failed",
    )


@pytest.mark.parametrize(
    ("cert", "message"),
    [
        (None, "receipt is missing"),
        ({}, "receipt is malformed"),
        ({"status": "VERIFIED", "exit_code": False}, "receipt is malformed"),
        ({"status": "FAILED", "exit_code": 0}, "receipt is malformed"),
        ({"status": "INFRA_ERROR", "exit_code": 2}, "verifier reported an error"),
    ],
)
def test_error_reports(cert: dict[str, object] | None, message: str) -> None:
    _assert_badge(render_badge_svg(cert), "#6e7781", "Error / Missing Receipt")
    assert message in render_pr_summary_md(cert)


@pytest.mark.parametrize("exit_code", [1, 2])
def test_receipt_exit_mismatch(authoritative_cert: dict[str, object], exit_code: int) -> None:
    _assert_badge(
        render_badge_svg(authoritative_cert, verifier_exit_code=exit_code),
        "#6e7781", "Error / Missing Receipt",
    )
    summary = render_pr_summary_md(authoritative_cert, verifier_exit_code=exit_code)
    assert f"Verifier exit code {exit_code} disagrees with receipt exit code 0" in summary


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_badge_link_is_xml_escaped(scheme: str) -> None:
    url = f'{scheme}://example.com/report?a="1"&b=<2>'
    root = ET.fromstring(render_badge_svg(None, link_url=url))
    link = root.find(f"{SVG}a")
    assert link.attrib == {"href": url, "target": "_blank"}
    assert link.find(f"{SVG}rect") is not None


@pytest.mark.parametrize(
    "url",
    ["javascript:alert(1)", "data:image/svg+xml,abc", "file:///tmp/file", "//example.com",
     "https:///path", "https://[invalid", "https://example.com/\x00"],
)
def test_unsafe_badge_link_is_omitted(url: str) -> None:
    root = ET.fromstring(render_badge_svg(None, link_url=url))
    assert root.find(f"{SVG}a") is None


def test_summary_shows_receipt_fields_and_separate_root_coverage(
    authoritative_cert: dict[str, object],
) -> None:
    summary = render_pr_summary_md(authoritative_cert)
    for key in (
        "status", "reason_code", "exit_code", "trust_level", "authoritative", "sandboxed",
        "input_sha256", "export_sha256", "deepmind_repo_commit", "audited_targets",
        "local_axioms", "disallowed_axioms", "elapsed_seconds",
    ):
        assert f"| `{key}` |" in summary
    assert "| `kernel_replayed_roots` | `arithmetic` |" in summary
    assert "| `inventory_only_private_roots` | `privateInventory` |" in summary
    assert "| `elapsed_seconds` | `1.25` |" in summary


def test_summary_keeps_receipt_text_in_its_cell(authoritative_cert: dict[str, object]) -> None:
    authoritative_cert["audited_targets"] = ["name`|value\n## heading"]
    summary = render_pr_summary_md(authoritative_cert)
    assert r"| `audited_targets` | ``name`\|value\n## heading`` |" in summary


@pytest.mark.parametrize("data", [None, b"{broken", b"[]", b"\xff"])
def test_reporting_cli_handles_unreadable_receipts(tmp_path: Path, data: bytes | None) -> None:
    cert, badge, summary, step_summary, output = (
        tmp_path / name for name in ("cert.json", "badge.svg", "summary.md", "step.md", "outputs")
    )
    if data is not None:
        cert.write_bytes(data)
    output.write_text("previous-output=kept\n")
    step_summary.write_text("Earlier step\n")
    subprocess.run(
        [
            sys.executable, "-B", "-m", "qcert.reporting", "--cert", str(cert), "--exit-code", "2",
            "--badge-out", str(badge), "--summary-out", str(summary), "--github-step-summary",
            str(step_summary), "--github-output", str(output),
        ],
        cwd=ROOT, check=True,
    )
    _assert_badge(badge.read_text(), "#6e7781", "Error / Missing Receipt")
    assert step_summary.read_text() == "Earlier step\n\n" + summary.read_text()
    outputs = _read_outputs(output)
    assert outputs["previous-output"] == "kept"
    assert outputs["exit-code"] == "2"
    assert outputs["reason-code"] == ("MISSING_RECEIPT" if data is None else "MALFORMED_RECEIPT")


def _yaml_entries(document: str, section: str) -> dict[str, str]:
    # Parse the indented metadata entries in the action's fixed YAML layout.
    block = re.search(rf"(?m)^{section}:\n((?: +[^\n]+\n)+)", document).group(1)
    return dict(re.findall(r"(?m)^  ([\w-]+):\n((?:    [^\n]+\n)+)", block))


def _yaml_steps(document: str) -> list[str]:
    marker = re.search(r"(?m)^( +)steps:\n", document)
    indent = marker[1] + "  "
    return re.split(rf"(?m)^{indent}- ", document[marker.end():])[1:]


def _action_command(inputs: dict[str, str]) -> tuple[str, dict[str, str]]:
    document = ACTION.read_text()
    values = {}
    for name, entry in _yaml_entries(document, "inputs").items():
        default = re.search(r"(?m)^    default: (.+)$", entry)
        if default:
            scalar = default[1]
            values[name] = json.loads(scalar) if scalar.startswith('"') else scalar
    values.update(inputs)

    step, = _yaml_steps(document)
    assert step.startswith("id: verify\n")
    assert "\n      shell: bash\n" in step
    env_entries = re.findall(r"(?m)^        (\w+): \$\{\{ ([\w.-]+) \}\}$", step)
    env = {
        name: str(ACTION.parent) if expression == "github.action_path"
        else values.get(expression.removeprefix("inputs."), "")
        for name, expression in env_entries
    }
    script = step.split("\n      run: |\n", maxsplit=1)[1]
    return "\n".join(line.removeprefix(" " * 8) for line in script.splitlines()), env


def _read_outputs(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def test_action_and_consumer_workflow_structure() -> None:
    action = ACTION.read_text()
    inputs = _yaml_entries(action, "inputs")
    assert set(inputs) == {
        "lean-file", "repo-path", "repo-ref", "mode", "require-sandbox", "docker-image", "targets",
        "cert-out", "badge-out", "badge-url", "summary-out",
    }
    assert "required: true" in inputs["lean-file"]
    assert f"default: {PINNED_REF}" in inputs["repo-ref"]
    assert 'default: "true"' in inputs["require-sandbox"]
    for name, suffix in (("cert", "certificate.json"), ("badge", "badge.svg"), ("summary", "summary.md")):
        assert f"default: qcert-{suffix}" in inputs[f"{name}-out"]
    outputs = _yaml_entries(action, "outputs")
    assert set(outputs) == {
        "status", "reason-code", "exit-code", "trust-level", "authoritative", "input-sha256",
        "export-sha256", "cert-path", "badge-path", "summary-path",
    }
    for name, entry in outputs.items():
        assert f"value: ${{{{ steps.verify.outputs.{name} }}}}" in entry
    assert "\nruns:\n  using: composite\n" in action

    workflow = WORKFLOW.read_text()
    assert "runs-on: ubuntu-24.04" in workflow
    steps = _yaml_steps(workflow)
    consumers = {
        re.search(r"(?m)^        id: (\w+)$", step)[1]: step
        for step in steps if "uses: ./.github/actions/qcert-action" in step
    }
    assert set(consumers) == {"verified", "rejected", "mismatch", "missing"}
    assert all("continue-on-error: true" in consumers[name] for name in consumers if name != "verified")
    assert "repo-ref: " in consumers["mismatch"]
    assert "tests/fixtures/missing.lean" in consumers["missing"]
    missing_index = steps.index(consumers["missing"])
    assert any("cp reports/verified.json reports/missing.json" in step for step in steps[:missing_index])


@pytest.mark.parametrize(
    ("case", "lean_file", "expected_code", "status", "reason", "color", "label"),
    [
        ("valid", "valid_no_print", 0, "VERIFIED", "OK", "#bf8700", "Elaboration Audit Only"),
        ("unsound", "unsound_sorry", 1, "AXIOM_VIOLATION", "AXIOM_VIOLATION", "#cf222e",
         "Verification Failed"),
        ("missing", "missing", 2, "INVALID_INPUT", "INVALID_INPUT", "#6e7781", "Error / Missing Receipt"),
        ("wrong-sha", "valid_no_print", 2, "ERROR", "MISSING_RECEIPT", "#6e7781",
         "Error / Missing Receipt"),
        ("invalid-mode", "valid_no_print", 2, "ERROR", "MISSING_RECEIPT", "#6e7781",
         "Error / Missing Receipt"),
    ],
)
def test_composite_action_runs_real_verifier(
    fqc_repo: Path, tmp_path: Path, authoritative_cert: dict[str, object], case: str,
    lean_file: str, expected_code: int, status: str, reason: str, color: str, label: str,
) -> None:
    cert = tmp_path / "artifacts with spaces" / "receipt.json"
    badge, summary = cert.with_suffix(".svg"), cert.with_suffix(".md")
    log, output = tmp_path / "step-summary.md", tmp_path / "output"
    if expected_code == 2:
        cert.parent.mkdir()
        cert.write_text(json.dumps(authoritative_cert))
        _assert_badge(render_badge_svg(authoritative_cert), "#2da44e", "Verified by Lean 4 Kernel")

    ref = subprocess.check_output(["git", "-C", str(fqc_repo), "rev-parse", "HEAD"], text=True).strip()
    script, env = _action_command({
        "lean-file": str(ROOT / "tests/fixtures" / f"{lean_file}.lean"),
        "repo-path": str(fqc_repo),
        "repo-ref": "0" * 40 if case == "wrong-sha" else ref,
        "mode": "invalid" if case == "invalid-mode" else "local",
        "require-sandbox": "false",
        "targets": "  , arithmetic,\n\tarithmetic \r\n" if case == "valid" else "",
        "cert-out": str(cert), "badge-out": str(badge), "summary-out": str(summary),
        "badge-url": "https://example.com/build?a=1&b=2",
    })
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path, text=True, capture_output=True, timeout=120, check=False,
        env={
            **os.environ, **env, "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(log), "GITHUB_OUTPUT": str(output),
        },
    )
    assert result.returncode == expected_code, (result.stdout, result.stderr)
    root = _assert_badge(badge.read_text(), color, label)
    assert root.find(f"{SVG}a").get("href") == env["BADGE_URL"]
    assert log.read_text() == "\n" + summary.read_text()
    if expected_code == 2:
        assert "Error / Missing Receipt" in summary.read_text()
    outputs = _read_outputs(output)
    assert set(outputs) == set(_yaml_entries(ACTION.read_text(), "outputs"))
    assert outputs["status"] == status
    assert outputs["reason-code"] == reason
    assert outputs["exit-code"] == str(expected_code)
    assert outputs["authoritative"] == "false"
    assert outputs["export-sha256"] == ""
    assert outputs["cert-path"] == str(cert)
    assert outputs["badge-path"] == str(badge)
    assert outputs["summary-path"] == str(summary)

    if case == "wrong-sha":
        assert "Reference HEAD mismatch" in result.stderr
        assert not result.stdout
    if reason == "MISSING_RECEIPT":
        assert not cert.exists()
        assert outputs["input-sha256"] == ""
        return
    receipt = json.loads(cert.read_bytes())
    assert receipt["exit_code"] == expected_code
    assert receipt["status"] == status
    assert receipt["authoritative"] is False
    assert outputs["input-sha256"] == (receipt["input_sha256"] or "")
    if case == "valid":
        assert receipt["expected_targets"] == ["arithmetic"]
        assert outputs["trust-level"] == "LOCAL_ELABORATION_AUDIT"
