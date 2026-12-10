"""Release contract checks and a stdlib-only verifier for the built distributions."""

from __future__ import annotations

import re
import sys
import tarfile
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.2.1"
REPOSITORY = "https://github.com/gouthamaenugu/qcert"
EXTRAS = {
    "qiskit": ["qiskit>=1.2"],
    "cirq": ["cirq-core>=1.4"],
    "dev": ["pytest>=8.0", "ruff>=0.6"],
}


def test_project_metadata():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["name"] == "qcert"
    assert project["version"] == VERSION
    assert project["dependencies"] == []
    assert project["optional-dependencies"] == EXTRAS
    assert project["scripts"] == {"qcert": "qcert.cli:main"}
    assert project["urls"] == {
        "Homepage": REPOSITORY,
        "Repository": REPOSITORY,
        "Issues": f"{REPOSITORY}/issues",
    }
    assert project["license"] == "Apache-2.0"
    assert project["license-files"] == ["LICENSE"]
    license_text = (ROOT / "LICENSE").read_text()
    assert "Apache License" in license_text
    assert "Version 2.0, January 2004" in license_text
    assert "END OF TERMS AND CONDITIONS" in license_text
    assert "Copyright 2026 Goutham Reddy Aenugu" in license_text


def test_pypi_workflow_gates_and_permissions():
    workflow = (ROOT / ".github/workflows/publish-pypi.yml").read_text()
    triggers_and_permissions, jobs = workflow.split("\njobs:\n")
    assert re.search(r"(?m)^  release:\n    types: \[published\]$", triggers_and_permissions)
    assert re.search(
        r"(?m)^  workflow_dispatch:\n    inputs:\n      dry_run:\n"
        r"(?:        description: .+\n)?        type: boolean\n        default: true$",
        triggers_and_permissions,
    )
    build, publish = jobs.split("\n  publish-pypi:\n")
    assert build.startswith("  build-and-smoke:\n")
    assert not re.search(r"id-token:\s*write", triggers_and_permissions + build)
    assert re.search(r"(?m)^    if: github\.event_name == 'release'$", publish)
    assert re.search(r"(?m)^    needs: \[build-and-smoke\]$", publish)
    assert re.search(r"(?m)^    permissions:\n      id-token: write$", publish)
    assert re.search(r"(?m)^    environment:\n      name: pypi$", publish)
    assert "pypa/gh-action-pypi-publish" not in triggers_and_permissions + build
    assert "pypa/gh-action-pypi-publish@release/v1" in publish
    assert "QCERT_APPROVED_RELEASE_SHA" in build
    assert "QCERT_APPROVED_RELEASE_SHA" in publish
    assert 'test "$GITHUB_SHA" = "$BUILD_SHA"' in publish


def test_release_docs():
    readme = (ROOT / "README.md").read_text()
    changelog = (ROOT / "CHANGELOG.md").read_text()
    for text in (readme, changelog):
        assert not re.search(r"\b(?:TODO|TBD)\b", text, re.IGNORECASE)
    for token in (
        "qcert verify --docker",
        "SANDBOXED_KERNEL_REPLAY",
        "LOCAL_ELABORATION_AUDIT",
    ):
        assert token in readme
        assert token in changelog
    for command in (
        "uv pip install qcert",
        "qcert demo rus --budget 3 --cost-per-attempt 1",
        "qcert transpile bell.qasm",
        "qcert extract Bell.lean",
        "qcert extract --discoveries",
        "qcert verify --mode local",
    ):
        assert command in readme
    assert "OPENQASM 3.0;" in readme
    assert ".github/actions/qcert-action" in readme


def verify_distributions(dist: Path) -> None:
    """Verify the exact artifacts before installing or uploading them in CI."""
    prefix = f"qcert-{VERSION}"
    wheel_name = f"{prefix}-py3-none-any.whl"
    sdist_name = f"{prefix}.tar.gz"
    # uv can add a .gitignore to its output directory.
    assert {p.name for p in dist.iterdir()} - {".gitignore"} == {wheel_name, sdist_name}
    license_bytes = (ROOT / "LICENSE").read_bytes()

    info = f"{prefix}.dist-info"
    with ZipFile(dist / wheel_name) as wheel:
        assert wheel.read(f"{info}/licenses/LICENSE") == license_bytes
        metadata = BytesParser().parsebytes(wheel.read(f"{info}/METADATA"))

    assert metadata["Name"] == "qcert"
    assert metadata["Version"] == VERSION
    assert metadata["License-Expression"] == "Apache-2.0"
    assert metadata.get_all("License-File") == ["LICENSE"]
    assert sorted(metadata.get_all("Provides-Extra", [])) == sorted(EXTRAS)

    # Each Requires-Dist must apply only when its declared extra is selected.
    requirements = []
    for value in metadata.get_all("Requires-Dist", []):
        requirement, _, marker = value.partition(";")
        extra = re.fullmatch(r"""\s*extra\s*==\s*["']([\w-]+)["']\s*""", marker)
        assert extra, f"Unexpected dependency marker in {value!r}"
        requirements.append((extra[1], re.sub(r"[\s()]+", "", requirement)))
    assert sorted(requirements) == sorted(
        (extra, requirement) for extra, deps in EXTRAS.items() for requirement in deps
    )

    with tarfile.open(dist / sdist_name, "r:gz") as sdist:
        names = set(sdist.getnames())
        for excluded in ("tailbounds_certificate.json", "LAUNCH_KIT_V01.md", "RELEASE_NOTES_v0.2.0.md"):
            assert f"{prefix}/{excluded}" not in names, f"Unexpected excluded file in sdist: {excluded}"
        assert not any(
            name == f"{prefix}/dist" or name.startswith(f"{prefix}/dist_") or "/dist_" in name
            for name in names
        ), f"Unexpected dist_* entries in sdist: {sorted(n for n in names if 'dist_' in n)}"
        license_file = sdist.extractfile(f"{prefix}/LICENSE")
        assert license_file is not None and license_file.read() == license_bytes


if __name__ == "__main__":
    verify_distributions(Path(sys.argv[1]))
    print("Verified qcert wheel metadata and the license in both distributions.")
