from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = ROOT / "scripts" / "ab_backends.py"
    spec = importlib.util.spec_from_file_location("ab_backends_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _entry(log_loss: float, n: int = 10, lo: float = -0.01) -> dict:
    return {
        "n": n,
        "log_loss": log_loss,
        "ci": {"delta_log_loss": {"lo": lo, "hi": 0.05}},
    }


def test_tabpfn_decision_requires_ci_above_zero():
    module = _load()

    enabled = module.tabpfn_decision({"tabpfn": _entry(0.4, lo=0.01)})
    uncertain = module.tabpfn_decision({"tabpfn": _entry(0.4, lo=-0.01)})
    missing = module.tabpfn_decision({})

    assert enabled["enable"] is True
    assert uncertain["enable"] is False
    assert missing["enable"] is False


def test_blend_decision_picks_lowest_holdout_log_loss():
    module = _load()
    report = {
        "logreg": _entry(0.6),
        "hist_gb": _entry(0.5),
        "tabpfn": _entry(0.2),
    }

    decision = module.blend_decision(report)

    assert decision["backend"] == "hist_gb"


def test_build_report_prioritizes_tabpfn_before_native_backends(monkeypatch):
    module = _load()
    captured = {}

    monkeypatch.setattr(
        module,
        "time_holdout",
        lambda rows, days: (
            [{"features": {"x": 0.0}, "actual": 0}],
            [{"features": {"x": 1.0}, "actual": 1}],
        ),
    )

    def fake_collect(train, holdout, names, **kwargs):
        captured["names"] = names
        return {name: [] for name in names}

    monkeypatch.setattr(module, "collect_backend_holdout", fake_collect)

    module.build_report(
        [],
        60,
        ["logreg", "tabpfn", "catboost", "hist_gb"],
        model_path="/tmp/tabpfn.safetensors",
    )

    assert captured["names"] == ["tabpfn", "logreg", "catboost", "hist_gb"]


def test_build_report_passes_tabpfn_model_settings(monkeypatch):
    module = _load()
    captured = {}

    monkeypatch.setattr(
        module,
        "time_holdout",
        lambda rows, days: (
            [{"features": {"x": 0.0}, "actual": 0}],
            [{"features": {"x": 1.0}, "actual": 1}],
        ),
    )

    def fake_collect(train, holdout, names, **kwargs):
        captured["names"] = names
        captured["kwargs"] = kwargs
        return {"tabpfn": [(0.75, 1, holdout[0])]}

    monkeypatch.setattr(module, "collect_backend_holdout", fake_collect)

    payload = module.build_report(
        [],
        60,
        ["tabpfn"],
        model_path="/tmp/tabpfn.safetensors",
        model_version="v3.5-fast",
    )

    assert captured["names"] == ["tabpfn"]
    assert captured["kwargs"] == {
        "model_path": "/tmp/tabpfn.safetensors",
        "model_version": "v3.5-fast",
    }
    assert payload["tabpfn_decision"]["enable"] is False


def test_blend_entry_uses_top_two_non_tabpfn_backends():
    module = _load()
    predictions = {
        "hist_gb": [(0.8, 1, {"event_uid": "a"}), (0.2, 0, {"event_uid": "b"})],
        "logreg": [(0.6, 1, {"event_uid": "a"}), (0.4, 0, {"event_uid": "b"})],
        "tabpfn": [(0.9, 1, {"event_uid": "a"}), (0.1, 0, {"event_uid": "b"})],
    }
    report = {
        "hist_gb": _entry(0.3),
        "logreg": _entry(0.5),
        "tabpfn": _entry(0.1),
    }

    blend = module._blend_entry(predictions, report, "hist_gb", 50, 7)

    assert blend is not None
    assert blend["components"] == ["hist_gb", "logreg"]
    assert blend["n"] == 2
    assert blend["ci"]["resamples"] == 50
