"""Docker selection, fail-closed replay, and image publication checks."""

from __future__ import annotations

import json
import os
import socket
import subprocess
from pathlib import Path

import pytest

from qcert import cli
from qcert.verifier import assert_authoritative_receipt, runner

FIXTURES = Path(__file__).parent / "fixtures"
VALID = FIXTURES / "valid_no_print.lean"
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/docker-lean435.yml"


@pytest.mark.parametrize(("system", "expected_mode"), [("Darwin", "local"), ("Linux", "sandbox")])
def test_platform_default(monkeypatch: pytest.MonkeyPatch, system: str, expected_mode: str) -> None:
    monkeypatch.setattr(cli.platform, "system", lambda: system)
    monkeypatch.setattr(cli, "resolve_docker_image", lambda _: pytest.fail("Docker was requested"))

    def verify(source, repo, *, mode, docker_image, require_sandbox, **kwargs):
        assert mode == expected_mode
        assert docker_image is None
        assert require_sandbox is False
        return runner.VerificationCertificate(str(source), [], exit_code=0)

    monkeypatch.setattr(cli, "verify_lean_file", verify)
    assert cli.main(["verify", str(VALID), "--repo", "reference"]) == 0


@pytest.mark.parametrize("docker_args", [["--docker"], ["--docker-image", "foo"]])
def test_explicit_local_conflicts_with_docker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], docker_args: list[str]
) -> None:
    monkeypatch.setattr(cli, "resolve_docker_image", lambda _: pytest.fail("Docker was requested"))
    monkeypatch.setattr(cli, "verify_lean_file", lambda *a, **kw: pytest.fail("Verification ran"))
    args = ["verify", str(VALID), "--repo", "reference", "--mode", "local", *docker_args]
    assert cli.main(args) == 2
    captured = capsys.readouterr()
    receipt = json.loads(captured.out)
    assert receipt["schema_version"] == "qcert.certificate.v2"
    assert receipt["status"] == receipt["reason_code"] == "INVALID_INPUT"
    assert receipt["exit_code"] == 2
    assert "--mode local cannot be combined" in captured.err


@pytest.mark.parametrize(
    ("docker_args", "explicit"), [(["--docker"], None), (["--docker-image", "foo"], "foo")]
)
def test_docker_cli_selects_sandbox(
    monkeypatch: pytest.MonkeyPatch, docker_args: list[str], explicit: str | None
) -> None:
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")

    def resolve(image):
        assert image == explicit
        return "resolved-image"

    def verify(source, repo, *, mode, docker_image, require_sandbox, **kwargs):
        assert mode == "sandbox"
        assert docker_image == "resolved-image"
        assert require_sandbox is True
        return runner.VerificationCertificate(str(source), [], exit_code=0)

    monkeypatch.setattr(cli, "resolve_docker_image", resolve)
    monkeypatch.setattr(cli, "verify_lean_file", verify)
    assert cli.main(["verify", str(VALID), "--repo", "reference", *docker_args]) == 0


def test_require_sandbox_on_darwin_without_docker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fqc_repo: Path
) -> None:
    monkeypatch.setattr(runner.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner, "_verify_project", lambda *a: pytest.fail("Local verification ran"))
    assert cli.main(["verify", str(VALID), "--repo", str(fqc_repo), "--require-sandbox"]) == 2
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["reason_code"] == "INFRA_UNAVAILABLE"
    assert receipt["authoritative"] is False


def test_python_api_accepts_image_with_default_mode(
    monkeypatch: pytest.MonkeyPatch, fqc_repo: Path
) -> None:
    monkeypatch.setattr(runner, "_verify_project", lambda *a: pytest.fail("Local verification ran"))

    def verify_in_docker(cert, snapshot, repo, image, allow_empty, deadline):
        assert image == "api-image"
        assert snapshot.read_bytes() == VALID.read_bytes()
        assert repo == fqc_repo
        cert.exit_code = 0
        return cert

    monkeypatch.setattr(runner, "_verify_in_docker", verify_in_docker)
    assert runner.verify_lean_file(VALID, fqc_repo, docker_image="api-image").exit_code == 0


@pytest.mark.parametrize(
    ("explicit", "docker_env", "sandbox_env", "expected"),
    [
        ("explicit", "docker-env", "sandbox-env", "explicit"),
        ("", "docker-env", "sandbox-env", "docker-env"),
        (None, "", "sandbox-env", "sandbox-env"),
    ],
)
def test_image_overrides_skip_inspect(
    monkeypatch: pytest.MonkeyPatch, explicit, docker_env, sandbox_env, expected
) -> None:
    monkeypatch.setattr(runner, "_run", lambda *a: pytest.fail("Docker was probed"))
    env = {"QCERT_DOCKER_IMAGE": docker_env, "QCERT_SANDBOX_IMAGE": sandbox_env}
    assert runner.resolve_docker_image(explicit, env=env) == expected


@pytest.mark.parametrize(
    ("cached", "owner", "fail_first"),
    [
        (runner.LOCAL_DOCKER_IMAGE, "", False),
        (runner.GHCR_DOCKER_IMAGE, "", False),
        ("ghcr.io/another-owner/qcert-bwrap-lean435:v4.35.0", "another-owner", True),
    ],
)
def test_cached_images_are_probed_in_order_with_separate_timeouts(
    monkeypatch: pytest.MonkeyPatch, cached: str, owner: str, fail_first: bool
) -> None:
    probes = []
    times = iter([100.0, 200.0])
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(times))

    def run(command, deadline):
        assert command[:-1] == ["docker", "image", "inspect", "--format", "{{.Id}}"]
        image = command[-1]
        probes.append((image, deadline))
        if fail_first and len(probes) == 1:
            raise subprocess.TimeoutExpired(command, 3)
        return subprocess.CompletedProcess(command, 0 if image == cached else 1)

    monkeypatch.setattr(runner, "_run", run)
    env = {"QCERT_GHCR_OWNER": owner}
    assert runner.resolve_docker_image(env=env, timeout_seconds=3) == cached
    expected = [(runner.LOCAL_DOCKER_IMAGE, 103.0)]
    if cached != runner.LOCAL_DOCKER_IMAGE:
        expected.append((cached, 203.0))
    assert probes == expected


@pytest.mark.parametrize("inspect_error", [FileNotFoundError, subprocess.TimeoutExpired])
def test_unavailable_image_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fqc_repo: Path,
    inspect_error: type[Exception],
) -> None:
    for name in ("QCERT_DOCKER_IMAGE", "QCERT_SANDBOX_IMAGE", "QCERT_GHCR_OWNER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner, "_verify_project", lambda *a: pytest.fail("Local verification ran"))
    docker_calls = []
    real_run = runner._run

    def run(command, deadline, **kwargs):
        if command[0] == "git":
            return real_run(command, deadline, **kwargs)
        docker_calls.append(command)
        if command[1] == "image":
            if inspect_error is subprocess.TimeoutExpired:
                raise subprocess.TimeoutExpired(command, 10)
            raise FileNotFoundError("Docker executable missing")
        assert command[:8] == [
            "docker", "run", "--rm", "--privileged", "--network", "none", "--pull", "never"
        ]
        assert command[command.index("--") + 1] == runner.LOCAL_DOCKER_IMAGE
        if inspect_error is FileNotFoundError:
            raise FileNotFoundError("Docker executable missing")
        return subprocess.CompletedProcess(command, 125, "", "Docker image unavailable")

    monkeypatch.setattr(runner, "_run", run)
    assert cli.main(["verify", str(VALID), "--repo", str(fqc_repo), "--docker"]) == 2
    output = capsys.readouterr()
    receipt = json.loads(output.out)
    assert receipt["status"] == "INFRA_ERROR"
    assert receipt["reason_code"] == "INFRA_UNAVAILABLE"
    assert receipt["exit_code"] == 2
    assert receipt["authoritative"] is False
    assert output.err
    assert [call[-1] for call in docker_calls[:2]] == [
        runner.LOCAL_DOCKER_IMAGE, runner.GHCR_DOCKER_IMAGE
    ]
    assert len(docker_calls) == 3


def test_workflow_publishes_only_preflighted_platform_digests() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    build, manifest = workflow.split("\n  publish-manifest:\n")
    assert "branches: [main]" in build
    assert "tags: ['v*']" in build
    assert "default: false" in build
    assert "vars.QCERT_GHCR_OWNER || github.repository_owner" in build
    assert "platform: linux/amd64\n            runner: ubuntu-24.04\n" in build
    assert "platform: linux/arm64\n            runner: ubuntu-24.04-arm\n" in build
    assert '-f docker/Dockerfile.bwrap-lean435 docker/' in build
    assert 'docker image load --input "$RUNNER_TEMP/platform.tar"' in build
    assert "check_linux_bwrap_preflight(docker_image=" in build
    assert build.index("assert preflight.exit_code == 0") < build.index("skopeo copy")
    assert 'skopeo copy --preserve-digests "oci-archive:$RUNNER_TEMP/platform.tar"' in build
    assert '"docker://${IMAGE,,}@$digest"' in build
    assert "name: tested-digest-${{ matrix.arch }}" in build
    assert "needs: build-and-verify" in manifest
    assert "pattern: tested-digest-*" in manifest
    assert "docker buildx imagetools create" in manifest
    assert '"$image@$amd64" "$image@$arm64"' in manifest
    assert 'docker buildx imagetools inspect --raw "$image:v4.35.0"' in manifest
    assert "sort_by(.arch) == [" in manifest
    assert '{digest: $amd64, os: "linux", arch: "amd64"}' in manifest
    assert '{digest: $arm64, os: "linux", arch: "arm64"}' in manifest


def test_live_docker_cli(request: pytest.FixtureRequest, capsys: pytest.CaptureFixture[str]) -> None:
    required = os.environ.get("QCERT_REQUIRE_LIVE_DOCKER") == "1"
    if not required:
        host = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
        if host.startswith("unix://") and not (
            os.environ.get("DOCKER_CONTEXT") or os.environ.get("QCERT_SANDBOX_IMAGE")
        ):
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.settimeout(5)
                    client.connect(host.removeprefix("unix://"))
            except OSError as exc:
                pytest.skip(f"Docker socket unavailable: {exc}")
        else:
            try:
                daemon = subprocess.run(
                    ["docker", "info"], check=False, capture_output=True, text=True, timeout=10
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                pytest.skip(f"Docker daemon unavailable: {exc}")
            if daemon.returncode != 0:
                pytest.skip(f"Docker daemon unavailable: {daemon.stderr.strip()}")

    try:
        fqc_repo = request.getfixturevalue("fqc_repo")
    except pytest.skip.Exception as exc:
        pytest.fail(f"Live Docker verification needs the Lean reference checkout: {exc}")

    for fixture, expected in [(VALID, 0), (FIXTURES / "unsound_sorry.lean", 1)]:
        result = cli.main(["verify", str(fixture), "--repo", str(fqc_repo), "--docker"])
        captured = capsys.readouterr()
        receipt = json.loads(captured.out)
        assert result == receipt["exit_code"] == expected, captured.err
        if expected == 0:
            assert_authoritative_receipt(receipt)
        else:
            assert receipt["reason_code"] == "AXIOM_VIOLATION"
