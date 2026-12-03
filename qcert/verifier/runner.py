"""Lean 4 kernel verification runner & axiom auditor for `qcert`.

Executes `lake env lean` or `lake build` against a local `google-deepmind/formal-quantum-computation`
checkout, inspects `#print axioms` output against the strict Comparator allowlist
`{"propext", "Quot.sound", "Classical.choice"}`, rejects `sorryAx`, and emits a
tamper-evident SHA-256 verification certificate JSON.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

PERMITTED_AXIOMS = frozenset({"propext", "Quot.sound", "Classical.choice"})

_AXIOM_LINE_RE = re.compile(
    r"'([^']+)'\s+depends on axioms:\s*\[([^\]]*)\]"
)
_NO_AXIOM_LINE_RE = re.compile(
    r"'([^']+)'\s+does not depend on any axioms"
)


@dataclass(frozen=True)
class VerificationCertificate:
    """Machine-checkable verification receipt produced by the Lean 4 kernel."""

    status: str  # "VERIFIED" | "FAILED" | "AXIOM_VIOLATION"
    lean_file: str
    lean_file_sha256: str
    deepmind_repo_commit: str
    lean_toolchain: str
    elapsed_seconds: float
    theorem_axioms: dict[str, list[str]]
    disallowed_axioms: list[str]
    return_code: int
    stdout: str
    stderr: str

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": "qcert.certificate.v1",
            "status": self.status,
            "lean_file": self.lean_file,
            "lean_file_sha256": self.lean_file_sha256,
            "deepmind_repo_commit": self.deepmind_repo_commit,
            "lean_toolchain": self.lean_toolchain,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "permitted_axioms": sorted(PERMITTED_AXIOMS),
            "theorem_axioms": self.theorem_axioms,
            "disallowed_axioms": self.disallowed_axioms,
            "return_code": self.return_code,
        }


def parse_axioms(output: str) -> dict[str, list[str]]:
    """Extract theorem -> axioms mapping from Lean `#print axioms` output."""
    found: dict[str, list[str]] = {}
    for line in output.splitlines():
        m_none = _NO_AXIOM_LINE_RE.search(line)
        if m_none:
            found[m_none.group(1)] = []
            continue
        m = _AXIOM_LINE_RE.search(line)
        if m:
            thm = m.group(1)
            raw = [a.strip() for a in m.group(2).split(",") if a.strip()]
            found[thm] = raw
    return found


def verify_lean_file(
    lean_file: Path,
    deepmind_repo: Path,
    timeout_seconds: int = 300,
) -> VerificationCertificate:
    """Run Lean 4 kernel typechecking on `lean_file` using `deepmind_repo`'s Lake environment."""
    lean_file = lean_file.resolve()
    deepmind_repo = deepmind_repo.resolve()
    content_bytes = lean_file.read_bytes()
    file_hash = hashlib.sha256(content_bytes).hexdigest()

    env = os.environ.copy()
    elan_bin = str(Path.home() / ".elan" / "bin")
    if elan_bin not in env.get("PATH", ""):
        env["PATH"] = f"{elan_bin}:{env.get('PATH', '')}"

    commit = "unknown"
    try:
        commit = (
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=deepmind_repo, text=True
            ).strip()
        )
    except Exception:
        pass

    toolchain_path = deepmind_repo / "lean-toolchain"
    toolchain = toolchain_path.read_text().strip() if toolchain_path.exists() else "unknown"

    t0 = time.monotonic()
    proc = subprocess.run(
        ["lake", "env", "lean", str(lean_file)],
        cwd=deepmind_repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
    )
    elapsed = time.monotonic() - t0

    combined = proc.stdout + "\n" + proc.stderr
    axioms = parse_axioms(combined)
    disallowed = sorted(
        {
            ax
            for ax_list in axioms.values()
            for ax in ax_list
            if ax not in PERMITTED_AXIOMS
        }
    )

    if proc.returncode != 0:
        status = "FAILED"
    elif disallowed or "sorry" in combined.lower():
        status = "AXIOM_VIOLATION"
    else:
        status = "VERIFIED"

    return VerificationCertificate(
        status=status,
        lean_file=str(lean_file),
        lean_file_sha256=file_hash,
        deepmind_repo_commit=commit,
        lean_toolchain=toolchain,
        elapsed_seconds=elapsed,
        theorem_axioms=axioms,
        disallowed_axioms=disallowed,
        return_code=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
    )
