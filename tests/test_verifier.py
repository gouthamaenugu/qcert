"""Public verification behavior against the pinned Lean toolchain."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from qcert.cli import main
from qcert.verifier import assert_authoritative_receipt, runner, verify_lean_file

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("fixture", "code", "status", "reason"),
    [
        ("valid_no_print", 0, "VERIFIED", "OK"),
        ("valid_def_only", 0, "VERIFIED", "OK"),
        ("unsound_sorry", 1, "AXIOM_VIOLATION", "AXIOM_VIOLATION"),
        ("unused_local_axiom", 1, "AXIOM_VIOLATION", "LOCAL_AXIOM_FORBIDDEN"),
        ("private_local_axiom", 1, "AXIOM_VIOLATION", "LOCAL_AXIOM_FORBIDDEN"),
        ("custom_axiom_silent", 1, "AXIOM_VIOLATION", "LOCAL_AXIOM_FORBIDDEN"),
        ("bad_syntax", 1, "FAILED", "BUILD_ERROR"),
    ],
)
def test_cli_fixtures(
    fixture: str,
    code: int,
    status: str,
    reason: str,
    fqc_repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = FIXTURES / f"{fixture}.lean"
    original = source.read_bytes()
    output = tmp_path / "receipt.json"
    result = main(
        [
            "verify",
            str(source),
            "--repo",
            str(fqc_repo),
            "--mode",
            "local",
            "--cert",
            str(output),
        ]
    )
    captured = capsys.readouterr()
    receipt = json.loads(captured.out)
    assert result == receipt["exit_code"] == code, captured.err
    assert receipt["status"] == status, captured.err
    assert receipt["reason_code"] == reason
    assert receipt["schema_version"] == "qcert.certificate.v2"
    assert receipt["input_sha256"] == hashlib.sha256(original).hexdigest()
    assert receipt["input_sha256"] != receipt["derived_inventory_sha256"]
    assert len(receipt["derived_inventory_sha256"]) == 64
    assert source.read_bytes() == original
    assert json.loads(output.read_text()) == receipt
    assert receipt["sandboxed"] is False
    assert receipt["authoritative"] is False
    assert receipt["export_sha256"] is None
    assert receipt["kernel_replayed_roots"] == []
    if status == "VERIFIED":
        assert receipt["trust_level"] == "LOCAL_ELABORATION_AUDIT"
        expected = "count" if fixture == "valid_def_only" else "arithmetic"
        assert receipt["audited_targets"] == [expected]
        assert receipt["theorem_axioms"] == {expected: []}
        with pytest.raises(ValueError, match="SANDBOXED_KERNEL_REPLAY"):
            assert_authoritative_receipt(receipt)
    if fixture == "private_local_axiom":
        assert receipt["local_axioms"] == ["_private.SnapshotTarget.0.hidden"]
    if fixture == "unsound_sorry":
        assert receipt["disallowed_axioms"] == ["sorryAx"]


def test_missing_input(fqc_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["verify", str(tmp_path / "missing.lean"), "--repo", str(fqc_repo)]) == 2
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == receipt["reason_code"] == "INVALID_INPUT"
    assert receipt["input_sha256"] is None


def test_empty_module(fqc_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "empty.lean"
    source.write_text("module\n")
    args = ["verify", str(source), "--repo", str(fqc_repo), "--mode", "local"]
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["reason_code"] == "EMPTY_TARGETS"
    assert main([*args, "--allow-empty-targets"]) == 0
    assert json.loads(capsys.readouterr().out)["audited_targets"] == []


@pytest.mark.parametrize("target", ["nonexistent_thm", "True.intro"])
def test_missing_or_imported_target(
    target: str, fqc_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(
            [
                "verify",
                str(FIXTURES / "valid_no_print.lean"),
                "--repo",
                str(fqc_repo),
                "--mode",
                "local",
                "--target",
                "arithmetic",
                "--target",
                target,
            ]
        )
        == 1
    )
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "FAILED"
    assert receipt["reason_code"] == "MISSING_TARGET"
    assert receipt["expected_targets"] == ["arithmetic", target]
    assert receipt["audited_targets"] == ["arithmetic"]


def test_require_sandbox_on_darwin(
    monkeypatch: pytest.MonkeyPatch, fqc_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(runner.platform, "system", lambda: "Darwin")
    assert (
        main(
            [
                "verify",
                str(FIXTURES / "valid_no_print.lean"),
                "--repo",
                str(fqc_repo),
                "--mode",
                "local",
                "--require-sandbox",
            ]
        )
        == 2
    )
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "INFRA_ERROR"
    assert receipt["reason_code"] == "INFRA_UNAVAILABLE"
    assert receipt["authoritative"] is False


def test_timeout(fqc_repo: Path) -> None:
    receipt = verify_lean_file(FIXTURES / "valid_no_print.lean", fqc_repo, timeout_seconds=0)
    assert receipt.exit_code == 2
    assert receipt.reason_code == "TIMEOUT"


def test_private_theorem_is_audited(fqc_repo: Path, tmp_path: Path) -> None:
    source = tmp_path / "private.lean"
    source.write_text("module\n\nprivate theorem privateHole : False := by sorry\n")
    receipt = verify_lean_file(source, fqc_repo)
    assert receipt.exit_code == 1
    assert receipt.reason_code == "AXIOM_VIOLATION"
    assert receipt.theorem_axioms == {"_private.SnapshotTarget.0.privateHole": ["sorryAx"]}


def test_discoveries_json(fqc_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["extract", "--discoveries", "--repo", str(fqc_repo)]) == 0
    reports = json.loads(capsys.readouterr().out)
    assert {Path(report["blob_path"]).stem for report in reports} == {"Arcsin", "GroverFindAny"}
    assert {report["provenance"] for report in reports} == {"source-inspected"}


def test_sandbox_export_coverage_when_enabled(fqc_repo: Path, tmp_path: Path) -> None:
    image = os.environ.get("QCERT_SANDBOX_IMAGE")
    source = tmp_path / "coverage.lean"
    source.write_text(
        "module\n\nprivate theorem usedPrivate : True := trivial\n"
        "private theorem unusedPrivate : True := trivial\n"
        "public theorem publicRoot : True := usedPrivate\n"
    )
    receipt = verify_lean_file(source, fqc_repo, docker_image=image)
    assert receipt.exit_code == 0, (receipt.stdout, receipt.stderr)
    assert receipt.audited_targets == [
        "_private.SnapshotTarget.0.unusedPrivate",
        "_private.SnapshotTarget.0.usedPrivate",
        "publicRoot",
    ]
    if not image:
        assert receipt.kernel_replayed_roots == []
        assert receipt.authoritative is False
        return
    assert_authoritative_receipt(receipt.to_dict())
    assert receipt.sandboxed is True
    assert len(receipt.export_sha256) == 64
    assert receipt.kernel_replayed_roots == ["_private.SnapshotTarget.0.usedPrivate", "publicRoot"]
    assert receipt.inventory_only_private_roots == ["_private.SnapshotTarget.0.unusedPrivate"]


def test_authoritative_gate_rejects_contradictory_receipts() -> None:
    with pytest.raises(ValueError, match="SANDBOXED_KERNEL_REPLAY"):
        assert_authoritative_receipt(
            {
                "authoritative": True,
                "sandboxed": False,
                "trust_level": "SANDBOXED_KERNEL_REPLAY",
                "status": "FAILED",
                "exit_code": 1,
                "input_sha256": "a" * 64,
                "export_sha256": None,
            }
        )


def test_malformed_reference_manifest_returns_infra_exit_2(tmp_path: Path) -> None:
    bad_repo = tmp_path / "bad_repo"
    bad_repo.mkdir()
    (bad_repo / "lean-toolchain").write_text("leanprover/lean4:v4.35.0\n", encoding="utf-8")
    (bad_repo / "lake-manifest.json").write_text("{not valid json", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=bad_repo, check=True)
    subprocess.run(["git", "add", "."], cwd=bad_repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        cwd=bad_repo,
        check=True,
    )
    receipt = verify_lean_file(FIXTURES / "valid_no_print.lean", bad_repo, mode="local")
    assert receipt.exit_code == 2
    assert receipt.reason_code == "INFRA_UNAVAILABLE"
