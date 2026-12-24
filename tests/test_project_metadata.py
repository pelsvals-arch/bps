from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_supported_python_version_is_pinned():
    text = (ROOT / "pyproject.toml").read_text()

    assert 'requires-python = ">=3.14,<3.15"' in text


def test_pytest_is_not_a_runtime_dependency():
    text = (ROOT / "pyproject.toml").read_text()
    runtime = text.split("dependencies = [", 1)[1].split("]", 1)[0]

    assert "pytest" not in runtime


def test_lightgbm_is_quarantined_from_optional_dependencies():
    with (ROOT / "pyproject.toml").open("rb") as fh:
        project = tomllib.load(fh)

    extras = project["project"]["optional-dependencies"]
    # CVE-2026-92786: no patched lightgbm release; do not declare/install it.
    assert "lightgbm" not in extras
    assert any(dep.startswith("xgboost>=3.5") for dep in extras["xgboost"])
    assert any(dep.startswith("skops") for dep in project["project"]["dependencies"])


def test_catboost_is_declared_as_optional_dependency():
    with (ROOT / "pyproject.toml").open("rb") as fh:
        project = tomllib.load(fh)

    extras = project["project"]["optional-dependencies"]
    assert "catboost" in extras
    assert any(dep.startswith("catboost") for dep in extras["catboost"])


def test_release_version_is_1_0():
    from betdash import __version__

    assert 'version = "1.0.0"' in (ROOT / "pyproject.toml").read_text()
    assert __version__ == "1.0.0"


def test_release_notes_describe_post_release_state():
    text = (ROOT / "docs/RELEASE-1.0.md").read_text()

    assert "point to a single root commit" not in text
    assert "annotated tag `v1.0` still points to `4791dc2`" in text
    assert "Local work after the release lives on `master` and `impl`" in text
    assert "Backtest Lab" in text


def test_oof_performance_module_does_not_require_tabpfn_at_import():
    import subprocess
    import sys

    code = r"""
import importlib.util
import sys
sys.path.insert(0, "src")

class Blocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "tabpfn" or fullname.startswith("tabpfn."):
            raise ImportError("tabpfn blocked")
        return None

sys.meta_path.insert(0, Blocker())
spec = importlib.util.spec_from_file_location(
    "oof_performance_without_tabpfn", "tests/tennis/test_oof_performance.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print("imported")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert "imported" in result.stdout


def test_dev_extra_installs_api_test_dependencies() -> None:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        project = tomllib.load(fh)

    dev = project["project"]["optional-dependencies"]["dev"]
    assert any(dep.startswith("fastapi") for dep in dev)
    assert any(dep.startswith("uvicorn") for dep in dev)


def test_ci_installs_api_dependencies_for_api_tests() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert ci.count("pip install -e '.[dev,api]'") == 2
    assert "make audit PIP_AUDIT=pip-audit" in ci


def test_audit_target_supports_local_and_ci_environments() -> None:
    makefile = (ROOT / "Makefile").read_text()
    assert "PIP_AUDIT ?=" in makefile
    assert "$(PIP_AUDIT)" in makefile
