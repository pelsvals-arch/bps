from pathlib import Path


def test_supported_python_version_is_pinned():
    text = Path("pyproject.toml").read_text()

    assert 'requires-python = ">=3.12,<3.15"' in text


def test_pytest_is_not_a_runtime_dependency():
    text = Path("pyproject.toml").read_text()
    runtime = text.split("dependencies = [", 1)[1].split("]", 1)[0]

    assert "pytest" not in runtime


def test_catboost_is_declared_as_optional_dependency():
    text = Path("pyproject.toml").read_text()

    assert "catboost = [" in text


def test_release_version_is_1_0():
    from betdash import __version__

    assert 'version = "1.0.0"' in Path("pyproject.toml").read_text()
    assert __version__ == "1.0.0"


def test_release_notes_describe_post_release_state():
    text = Path("docs/RELEASE-1.0.md").read_text()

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
