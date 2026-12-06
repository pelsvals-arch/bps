from __future__ import annotations

import pytest

import betdash.models as models


def test_models_lazy_exports():
    assert models.EloRating.__name__ == "EloRating"
    assert models.GlickoRating.__name__ == "GlickoRating"
    assert callable(models.build_features)
    assert models.Trainer.__name__ == "Trainer"
    assert models.ModelRun.__name__ == "ModelRun"


def test_models_unknown_attr_raises():
    with pytest.raises(AttributeError):
        _ = models.not_a_real_export
