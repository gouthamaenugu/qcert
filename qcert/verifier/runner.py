"""Snapshot-based Lean elaboration audit and sandboxed kernel replay."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import BinaryIO

PERMITTED_AXIOMS = frozenset({"propext", "Quot.sound", "Classical.choice"})
LEAN_TOOLCHAIN = "leanprover/lean4:v4.35.0"
DEFAULT_GHCR_OWNER = "gouthamaenugu11"
LOCAL_DOCKER_IMAGE = "qcert-bwrap-lean435:v4.35.0"
GHCR_DOCKER_IMAGE = f"ghcr.io/{DEFAULT_GHCR_OWNER}/qcert-bwrap-lean435:v4.35.0"
LOCAL_TRUST = "LOCAL_ELABORATION_AUDIT"
SANDBOX_TRUST = "SANDBOXED_KERNEL_REPLAY"

_AXIOM_LINE_RE = re.compile(r"'([^']+)'\s+depends on axioms:\s*\[([^\]]*)\]")
_NO_AXIOM_LINE_RE = re.compile(r"'([^']+)'\s+does not depend on any axioms")
_DOCKER_REPO = "/qcert-reference"

# This program never imports SnapshotTarget as Lean code. It reads the private
# compiled environment with extension loading and initializers disabled.
_INVENTORY_SOURCE = """\
import Lean
import LeanExport.Basic

open Lean

def nameParts : Name → List Json
  | .anonymous => []
  | .str p s => nameParts p ++ [toJson s]
  | .num p n => nameParts p ++ [toJson n]

def audit (locals : Array (Name × ConstantInfo)) : CoreM Json := do
  let allowed := #[``propext, ``Quot.sound, ``Classical.choice]
  let mut axioms := #[]
  let mut targets := #[]
  for (name, info) in locals do
    match info with
    | .axiomInfo _ => axioms := axioms.push name.toString
    | .defnInfo _ | .thmInfo _ | .opaqueInfo _ =>
      let deps ← collectAxioms name
      targets := targets.push <| Json.mkObj [
        ("name", toJson name.toString),
        ("parts", toJson (nameParts name)),
        ("private", toJson (isPrivateName name)),
        ("axioms", toJson (deps.map Name.toString)),
        ("disallowed", toJson ((deps.filter (!allowed.contains ·)).map Name.toString))]
    | _ => pure ()
  return Json.mkObj [
    ("lean_version", toJson versionString),
    ("local_axioms", toJson axioms),
    ("targets", toJson targets)]

def main (args : List String) : IO Unit := do
  initSearchPath (← findSysroot)
  let mod := `SnapshotTarget
  let env ← importModules #[{ module := mod, importAll := true }] {}
  let some idx := env.getModuleIdx? mod
    | throw (IO.userError "SnapshotTarget is missing from the environment")
  let locals := env.constants.toList.toArray.filter (fun (name, _) =>
    env.getModuleIdxFor? name == some idx)
  if args == ["export"] then
    let roots := locals.filterMap fun (name, info) =>
      if isPrivateName name then none else
      match info with
      | .defnInfo _ | .thmInfo _ | .opaqueInfo _ => some name
      | _ => none
    LeanExport.dumpEnv env (some (roots.toList.mergeSort Name.lt))
  else
    let (result, _) ← (audit locals).toIO { fileName := "", fileMap := default } { env }
    IO.println result.compress
"""

_LAKE_FILE = """\
name = "qcert_snapshot"
defaultTargets = ["SnapshotTarget"]

[[lean_lib]]
name = "SnapshotTarget"
"""

_PREFLIGHT_SCRIPT = """\
set -eu
bwrap --ro-bind / / --dev /dev --proc /proc --unshare-all /bin/true
case "$(lean --version)" in
    "Lean (version 4.35.0,"*) ;;
    *) printf 'Expected Lean 4.35.0\n' >&2; exit 1 ;;
esac
prefix=$(lean --print-prefix)
for binary in leanexport leanchecker; do
    if ! test -x "$prefix/bin/$binary"; then
        printf 'Missing executable: %s\n' "$prefix/bin/$binary" >&2
        exit 1
    fi
done
export PATH="$prefix/bin:$PATH"
bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --chdir /tmp \\
    --unshare-all --die-with-parent /bin/sh -ec '
    leanexport Init -- True.intro > probe.ndjson
    leanchecker --silent --from-export probe.ndjson
'
"""


@dataclass(frozen=True)
class SandboxPreflight:
    status: str
    exit_code: int
    stderr: str = ""


@dataclass
class VerificationCertificate:
    """Verification outcome, diagnostics, and the exact scope of any kernel replay."""

    lean_file: str
    expected_targets: list[str]
    status: str = "INFRA_ERROR"
    reason_code: str = "INFRA_UNAVAILABLE"
    exit_code: int = 2
    trust_level: str | None = None
    sandboxed: bool = False
    authoritative: bool = False
    input_sha256: str | None = None
    derived_inventory_sha256: str | None = None
    export_sha256: str | None = None
    deepmind_repo_commit: str | None = None
    lean_toolchain: str | None = None
    checker_id: str | None = None
    policy: dict[str, object] = field(
        default_factory=lambda: {
            "permitted_axioms": sorted(PERMITTED_AXIOMS),
            "local_axioms": "forbidden",
        }
    )
    claim_scope: str = "NONE"
    audited_targets: list[str] = field(default_factory=list)
    kernel_replayed_roots: list[str] = field(default_factory=list)
    inventory_only_private_roots: list[str] = field(default_factory=list)
    local_axioms: list[str] = field(default_factory=list)
    theorem_axioms: dict[str, list[str]] = field(default_factory=dict)
    disallowed_axioms: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    stdout: str = ""
    stderr: str = ""

    @property
    def lean_file_sha256(self) -> str | None:
        return self.input_sha256

    @property
    def return_code(self) -> int:
        return self.exit_code

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        del data["stdout"], data["stderr"]
        return {"schema_version": "qcert.certificate.v2", **data}


class _InfraError(Exception):
    """Raised when verifier prerequisites or reference checkout metadata are unusable."""


def assert_authoritative_receipt(receipt_dict: Mapping[str, object]) -> None:
    """Reject receipts that do not establish successful sandboxed kernel replay."""
    export_sha = receipt_dict.get("export_sha256")
    input_sha = receipt_dict.get("input_sha256")
    if (
        receipt_dict.get("authoritative") is not True
        or receipt_dict.get("sandboxed") is not True
        or receipt_dict.get("trust_level") != SANDBOX_TRUST
        or receipt_dict.get("status") != "VERIFIED"
        or receipt_dict.get("exit_code") != 0
        or not isinstance(export_sha, str)
        or not export_sha
        or not isinstance(input_sha, str)
        or not input_sha
    ):
        raise ValueError(
            "A verified SANDBOXED_KERNEL_REPLAY receipt with authoritative=true, "
            "sandboxed=true, exit_code=0, and non-empty input/export digests is required"
        )


def parse_axioms(output: str) -> dict[str, list[str]]:
    """Parse Lean's human-readable output for legacy callers."""
    found: dict[str, list[str]] = {}
    for line in output.splitlines():
        if match := _NO_AXIOM_LINE_RE.search(line):
            found[match[1]] = []
        elif match := _AXIOM_LINE_RE.search(line):
            found[match[1]] = [a.strip() for a in match[2].split(",") if a.strip()]
    return found


def _run(
    command: list[str],
    deadline: float,
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_file: BinaryIO | None = None,
    output: BinaryIO | None = None,
) -> subprocess.CompletedProcess[str]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(command, 0)
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL if input_file is None else input_file,
        stdout=subprocess.PIPE if output is None else output,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def resolve_docker_image(
    explicit_image: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = 10.0,
) -> str:
    """Select a configured or locally cached image without pulling from a registry."""
    environment = os.environ if env is None else env
    configured = (
        explicit_image
        or environment.get("QCERT_DOCKER_IMAGE")
        or environment.get("QCERT_SANDBOX_IMAGE")
    )
    if configured:
        return configured

    owner = environment.get("QCERT_GHCR_OWNER")
    ghcr_image = f"ghcr.io/{owner}/{LOCAL_DOCKER_IMAGE}" if owner else GHCR_DOCKER_IMAGE
    for image in (LOCAL_DOCKER_IMAGE, ghcr_image):
        command = ["docker", "image", "inspect", "--format", "{{.Id}}", image]
        try:
            result = _run(command, time.monotonic() + timeout_seconds)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return image
    return LOCAL_DOCKER_IMAGE


def _lean_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in ("HOME", "ELAN_HOME") if key in os.environ}
    env.update(
        PATH=str(Path.home() / ".elan/bin") + os.pathsep + os.environ.get("PATH", os.defpath),
        ELAN_TOOLCHAIN=LEAN_TOOLCHAIN,
        LEAN_ABORT_ON_PANIC="1",
    )
    return env


def _docker_command() -> list[str]:
    return ["docker", "run", "--rm", "--privileged", "--network", "none", "--pull", "never"]


def _run_docker(
    args: list[str], deadline: float, *, input_file: BinaryIO | None = None
) -> subprocess.CompletedProcess[str]:
    container = "qcert-" + uuid.uuid4().hex
    command = [*_docker_command(), "--name", container, *args]
    try:
        return _run(command, deadline, input_file=input_file)
    except subprocess.TimeoutExpired:
        try:
            _run(["docker", "rm", "-f", container], time.monotonic() + 5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        raise


def check_linux_bwrap_preflight(
    docker_image: str | None = None, *, timeout_seconds: float = 30
) -> SandboxPreflight:
    """Check Linux namespaces and run the pinned exporter and checker on a smoke proof."""
    if docker_image is None and platform.system() != "Linux":
        return SandboxPreflight(
            "INFRA_UNAVAILABLE", 2, "Linux bubblewrap or --docker-image required"
        )
    deadline = time.monotonic() + timeout_seconds
    try:
        if docker_image is None:
            result = _run(["/bin/sh", "-c", _PREFLIGHT_SCRIPT], deadline, env=_lean_env())
        else:
            result = _run_docker(
                ["--entrypoint", "/bin/sh", "--", docker_image, "-c", _PREFLIGHT_SCRIPT], deadline
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return SandboxPreflight("INFRA_UNAVAILABLE", 2, str(exc))
    if result.returncode != 0:
        return SandboxPreflight(
            "INFRA_UNAVAILABLE", 2, result.stderr.strip() or "Bubblewrap or checker probe failed"
        )
    return SandboxPreflight("AVAILABLE", 0)


def _read_only_mounts(paths: Sequence[Path]) -> list[str]:
    return [arg for path in paths for arg in ("--ro-bind", str(path), str(path))]


def _sandbox_command(
    command: list[str],
    project: Path,
    reference: Path,
    prefix: Path,
    env: dict[str, str],
    *,
    writable: Path | None = None,
) -> list[str]:
    args = [
        "bwrap",
        "--ro-bind",
        "/",
        "/",
        "--tmpfs",
        "/home",
        "--tmpfs",
        "/root",
        "--tmpfs",
        "/run",
        "--tmpfs",
        "/var",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/tmp/home",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--clearenv",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--chdir",
        str(project),
        *_read_only_mounts((project, reference, prefix)),
    ]
    if writable is not None:
        args.extend(("--bind", str(writable), str(writable)))
    for key in ("PATH", "LEAN_PATH", "LEAN_ABORT_ON_PANIC"):
        args.extend(("--setenv", key, env[key]))
    args.extend(("--setenv", "HOME", "/tmp/home", "--", *command))
    return args


def _reference_search_path(repo: Path) -> str:
    # Use the reference's built artifacts directly. Running Lake in the checkout
    # could refresh its manifest/config caches or try to fetch dependencies.
    try:
        manifest = json.loads((repo / "lake-manifest.json").read_bytes())
        packages_dir = repo / manifest["packagesDir"]
        roots = [repo]
        for entry in manifest["packages"]:
            if entry["type"] == "git":
                roots.append(packages_dir / entry["name"] / (entry.get("subDir") or ""))
            elif entry["type"] == "path":
                roots.append(repo / entry["dir"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise _InfraError(f"Malformed or unreadable reference lake-manifest.json: {exc}") from exc
    return os.pathsep.join(str(root / ".lake/build/lib/lean") for root in roots)


def _prepare_project(project: Path) -> tuple[Path, Path]:
    (project / "lakefile.toml").write_text(_LAKE_FILE, encoding="utf-8")
    (project / "lean-toolchain").write_text(LEAN_TOOLCHAIN + "\n", encoding="utf-8")
    (project / "lake-manifest.json").write_text(
        json.dumps(
            {
                "version": "1.3.0",
                "packagesDir": ".lake/packages",
                "packages": [],
                "name": "qcert_snapshot",
                "lakeDir": ".lake",
                "fixedToolchain": False,
            }
        ),
        encoding="utf-8",
    )
    build = project / ".lake/build/lib/lean"
    build.mkdir(parents=True)
    inventory = project / "Inventory.lean"
    inventory.write_bytes(_INVENTORY_SOURCE.encode("utf-8"))
    return build, inventory


def _outcome(
    cert: VerificationCertificate, status: str, reason: str, code: int, message: str = ""
) -> VerificationCertificate:
    cert.status, cert.reason_code, cert.exit_code = status, reason, code
    if code and cert.authoritative:
        cert.sandboxed = cert.authoritative = False
        cert.trust_level = None
        cert.claim_scope = "NONE"
        cert.kernel_replayed_roots.clear()
        cert.inventory_only_private_roots.clear()
    if message:
        cert.stderr += message + "\n"
    return cert


def _launch_failed(result: subprocess.CompletedProcess[str]) -> bool:
    return (
        result.returncode in (126, 127)
        or any(line.startswith(("bwrap:", "env:")) for line in result.stderr.splitlines())
        or re.search(r"Lean default exited with (?:126|127)\b", result.stderr) is not None
        or "Error while interacting with Lean default kernel" in (result.stdout or "")
    )


def _exported_declarations(export: Path) -> set[tuple[str | int, ...]]:
    """Read declaration names from Lean 4.35 export records, preserving name components."""
    names: dict[int, tuple[str | int, ...]] = {0: ()}
    declarations = set()
    with export.open(encoding="utf-8") as stream:
        metadata = json.loads(next(stream, "{}"))
        if metadata.get("meta", {}).get("lean", {}).get("version") != "4.35.0":
            raise ValueError("Unexpected Lean version in kernel export")
        for line in stream:
            entry = json.loads(line)
            if "str" in entry:
                node = entry["str"]
                names[entry["in"]] = (*names[node["pre"]], node["str"])
            elif "num" in entry:
                node = entry["num"]
                names[entry["in"]] = (*names[node["pre"]], node["i"])
            for kind in ("thm", "def", "opaque"):
                if kind in entry:
                    declarations.add(names[entry[kind]["name"]])
    return declarations


def _record_inventory(cert: VerificationCertificate, inventory: dict) -> None:
    targets = sorted(inventory["targets"], key=lambda target: target["name"])
    cert.local_axioms = sorted(inventory["local_axioms"])
    cert.audited_targets = [target["name"] for target in targets]
    cert.theorem_axioms = {target["name"]: sorted(target["axioms"]) for target in targets}
    cert.disallowed_axioms = sorted(
        {axiom for target in targets for axiom in target["disallowed"]}
        | (set(cert.local_axioms) - PERMITTED_AXIOMS)
    )


def _verify_project(
    cert: VerificationCertificate,
    project: Path,
    repo: Path,
    sandbox: bool,
    allow_empty: bool,
    deadline: float,
) -> VerificationCertificate:
    env = _lean_env()
    prefix_result = _run(["lean", "--print-prefix"], deadline, cwd=project, env=env)
    if prefix_result.returncode != 0:
        return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, prefix_result.stderr)
    prefix = Path(prefix_result.stdout.strip()).resolve(strict=True)
    env["PATH"] = str(prefix / "bin") + os.pathsep + env["PATH"]
    env["LEAN_PATH"] = _reference_search_path(repo)
    lake = str(prefix / "bin/lake")
    build, inventory = _prepare_project(project)
    cert.derived_inventory_sha256 = hashlib.sha256(inventory.read_bytes()).hexdigest()
    cert.checker_id = "lake check/leanchecker" if sandbox else "lean/collectAxioms"

    def run_lean(
        args: list[str],
        *,
        writable: Path | None = None,
        output: BinaryIO | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = [lake, "env", "lean", *args]
        if sandbox:
            command = _sandbox_command(command, project, repo, prefix, env, writable=writable)
        return _run(command, deadline, cwd=project, env=env, output=output)

    compiled = run_lean(
        ["-o", str(build / "SnapshotTarget.olean"), "SnapshotTarget.lean"], writable=build
    )
    cert.stdout = compiled.stdout
    cert.stderr = compiled.stderr
    if compiled.returncode != 0:
        if _launch_failed(compiled):
            return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2)
        return _outcome(cert, "FAILED", "BUILD_ERROR", 1)

    audited = run_lean(["--run", inventory.name])
    cert.stderr += audited.stderr
    if audited.returncode != 0:
        if _launch_failed(audited):
            return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2)
        return _outcome(cert, "FAILED", "INVENTORY_ERROR", 1, audited.stdout)
    module_inventory = json.loads(audited.stdout)
    if module_inventory["lean_version"] != "4.35.0":
        return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, f"Expected {LEAN_TOOLCHAIN}")
    _record_inventory(cert, module_inventory)
    if not sandbox:
        cert.claim_scope = "ALL_LOCAL_THEOREMS_AND_DEFINITIONS_ELABORATION_AUDIT"

    if cert.local_axioms:
        return _outcome(cert, "AXIOM_VIOLATION", "LOCAL_AXIOM_FORBIDDEN", 1)
    if cert.disallowed_axioms:
        return _outcome(cert, "AXIOM_VIOLATION", "AXIOM_VIOLATION", 1)
    missing = sorted(set(cert.expected_targets) - set(cert.audited_targets))
    if missing:
        return _outcome(
            cert, "FAILED", "MISSING_TARGET", 1, "Missing targets: " + ", ".join(missing)
        )
    if not cert.audited_targets and not allow_empty:
        return _outcome(cert, "FAILED", "EMPTY_TARGETS", 1)
    if not sandbox:
        return _outcome(cert, "VERIFIED", "OK", 0)

    export = project / "SnapshotTarget.ndjson"
    with export.open("xb") as output:
        exported = run_lean(["--run", inventory.name, "export"], output=output)
    cert.stderr += exported.stderr
    if exported.returncode != 0:
        if _launch_failed(exported):
            return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2)
        return _outcome(cert, "FAILED", "EXPORT_ERROR", 1)
    export.chmod(0o444)
    with export.open("rb") as handle:
        cert.export_sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
    declarations = _exported_declarations(export)
    replayed, inventory_only, uncovered = [], [], []
    for target in module_inventory["targets"]:
        if tuple(target["parts"]) in declarations:
            replayed.append(target["name"])
        elif target["private"]:
            inventory_only.append(target["name"])
        else:
            uncovered.append(target["name"])
    if uncovered:
        return _outcome(
            cert,
            "FAILED",
            "EXPORT_COVERAGE_ERROR",
            1,
            "Missing from export: " + ", ".join(sorted(uncovered)),
        )

    # Lake independently checks the same bytes whose digest and roots were recorded above.
    checked = _run(
        [lake, "check", "--from-export", str(export)],
        deadline,
        cwd=project,
        env={**env, "TMPDIR": "/tmp"},
    )
    cert.stdout += checked.stdout
    cert.stderr += checked.stderr
    if checked.returncode != 0:
        if checked.returncode == 2 or _launch_failed(checked):
            return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2)
        if "is not permitted; it is used by" in checked.stderr:
            return _outcome(cert, "AXIOM_VIOLATION", "AXIOM_VIOLATION", 1)
        return _outcome(cert, "FAILED", "KERNEL_REPLAY_ERROR", 1)
    cert.kernel_replayed_roots = sorted(replayed)
    cert.inventory_only_private_roots = sorted(inventory_only)
    cert.trust_level = SANDBOX_TRUST
    cert.claim_scope = "KERNEL_REPLAY_OF_LISTED_ROOTS_WITH_LOCAL_DECLARATION_INVENTORY"
    cert.sandboxed = cert.authoritative = True
    return _outcome(cert, "VERIFIED", "OK", 0)


def _verify_in_docker(
    cert: VerificationCertificate,
    snapshot: Path,
    repo: Path,
    image: str,
    allow_empty: bool,
    deadline: float,
) -> VerificationCertificate:
    runner = Path(__file__).resolve()
    args = [
        "--interactive",
        "--entrypoint",
        "python3",
        "--volume",
        f"{repo}:{_DOCKER_REPO}:ro",
        "--volume",
        f"{runner}:/qcert-runner.py:ro",
        "--",
        image,
        "-B",
        "/qcert-runner.py",
        json.dumps(
            {
                "timeout_seconds": max(0, deadline - time.monotonic()),
                "expected_targets": cert.expected_targets,
                "allow_empty_targets": allow_empty,
            }
        ),
    ]
    with snapshot.open("rb") as input_file:
        result = _run_docker(args, deadline, input_file=input_file)
    if result.returncode != 0:
        return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, result.stderr)
    try:
        received = VerificationCertificate(**json.loads(result.stdout))
    except (ValueError, TypeError) as exc:
        return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, str(exc))
    if (
        received.input_sha256 != cert.input_sha256
        or received.deepmind_repo_commit != cert.deepmind_repo_commit
    ):
        return _outcome(
            cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, "Docker input identity mismatch"
        )
    received.lean_file = cert.lean_file
    return received


def _read_source(path: Path) -> bytes:
    if path.suffix != ".lean":
        raise ValueError("Expected a .lean file")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("Expected a regular .lean file")
        return handle.read()


def verify_lean_file(
    lean_file: Path,
    deepmind_repo: Path,
    timeout_seconds: float = 300,
    *,
    mode: str = "local",
    require_sandbox: bool = False,
    docker_image: str | None = None,
    expected_targets: Sequence[str] = (),
    allow_empty_targets: bool = False,
) -> VerificationCertificate:
    """Verify a read-once source snapshot and optionally replay its export in Linux bubblewrap."""
    started = time.monotonic()
    deadline = started + timeout_seconds
    lean_file = Path(lean_file).absolute()
    cert = VerificationCertificate(str(lean_file), list(dict.fromkeys(expected_targets)))
    sandbox = mode == "sandbox" or require_sandbox or docker_image is not None

    try:
        if mode not in ("local", "sandbox"):
            return _outcome(cert, "INVALID_INPUT", "INVALID_INPUT", 2, f"Unknown mode: {mode}")
        try:
            content = _read_source(lean_file)
        except (OSError, ValueError) as exc:
            return _outcome(cert, "INVALID_INPUT", "INVALID_INPUT", 2, str(exc))

        temp_base = "/tmp" if sandbox and platform.system() == "Linux" else None
        with tempfile.TemporaryDirectory(prefix="qcert-", dir=temp_base) as temp:
            project = Path(temp).resolve()
            snapshot = project / "SnapshotTarget.lean"
            snapshot.write_bytes(content)
            snapshot.chmod(0o444)
            cert.input_sha256 = hashlib.sha256(snapshot.read_bytes()).hexdigest()
            repo = Path(deepmind_repo).resolve(strict=True)
            cert.lean_toolchain = (repo / "lean-toolchain").read_text(encoding="utf-8").strip()
            if cert.lean_toolchain != LEAN_TOOLCHAIN:
                return _outcome(
                    cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, f"Expected {LEAN_TOOLCHAIN}"
                )
            commit = _run(
                [
                    "git",
                    "--no-optional-locks",
                    "-c",
                    f"safe.directory={repo}",
                    "-C",
                    str(repo),
                    "rev-parse",
                    "HEAD",
                ],
                deadline,
            )
            if commit.returncode != 0:
                return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, commit.stderr)
            cert.deepmind_repo_commit = commit.stdout.strip()
            if sandbox and docker_image is None:
                preflight = check_linux_bwrap_preflight(
                    timeout_seconds=min(30, max(0, deadline - time.monotonic())),
                )
                if preflight.exit_code:
                    if time.monotonic() >= deadline:
                        return _outcome(cert, "INFRA_ERROR", "TIMEOUT", 2, preflight.stderr)
                    return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, preflight.stderr)
            if docker_image is not None:
                cert = _verify_in_docker(
                    cert, snapshot, repo, docker_image, allow_empty_targets, deadline
                )
            else:
                if not sandbox:
                    cert.trust_level = LOCAL_TRUST
                _verify_project(cert, project, repo, sandbox, allow_empty_targets, deadline)
            if hashlib.sha256(snapshot.read_bytes()).hexdigest() != cert.input_sha256:
                return _outcome(cert, "FAILED", "SNAPSHOT_CHANGED", 1)
            inventory_path = project / "Inventory.lean"
            if (
                inventory_path.exists()
                and cert.derived_inventory_sha256 is not None
                and hashlib.sha256(inventory_path.read_bytes()).hexdigest()
                != cert.derived_inventory_sha256
            ):
                return _outcome(cert, "FAILED", "INVENTORY_SCRIPT_CHANGED", 1)
            return cert
    except subprocess.TimeoutExpired as exc:
        return _outcome(cert, "INFRA_ERROR", "TIMEOUT", 2, str(exc))
    except (OSError, _InfraError) as exc:
        return _outcome(cert, "INFRA_ERROR", "INFRA_UNAVAILABLE", 2, str(exc))
    except (ValueError, KeyError, TypeError) as exc:
        return _outcome(cert, "FAILED", "VERIFIER_OUTPUT_ERROR", 1, str(exc))
    finally:
        cert.elapsed_seconds = round(time.monotonic() - started, 3)


if __name__ == "__main__":
    # Internal Docker entry point. The image itself is part of the trusted verifier.
    request = json.loads(sys.argv[1])
    with tempfile.TemporaryDirectory(prefix="qcert-input-") as inbox:
        source = Path(inbox) / "SnapshotTarget.lean"
        with source.open("xb") as received:
            shutil.copyfileobj(sys.stdin.buffer, received)
        certificate = verify_lean_file(source, Path(_DOCKER_REPO), mode="sandbox", **request)
    print(json.dumps(asdict(certificate)))
