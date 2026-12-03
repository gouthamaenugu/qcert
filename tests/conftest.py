"""Options and fixtures for verification against a built reference checkout."""

import os
from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--fqc-repo", default=os.environ.get("QCERT_FQC_REPO"))
    parser.addoption("--require-live-lean", action="store_true")


@pytest.fixture(scope="session")
def fqc_repo(pytestconfig: pytest.Config) -> Path:
    configured = pytestconfig.getoption("--fqc-repo")
    if configured:
        repo = Path(configured).expanduser().resolve()
    else:
        parents = Path(__file__).resolve().parents
        repo = next(
            (
                parent / "formal-quantum-computation"
                for parent in parents
                if (parent / "formal-quantum-computation").is_dir()
            ),
            parents[2] / "formal-quantum-computation",
        )
    if not (repo / "lean-toolchain").is_file():
        message = f"formal-quantum-computation checkout missing at {repo}"
        if pytestconfig.getoption("--require-live-lean"):
            pytest.fail(message)
        pytest.skip(message)
    return repo
