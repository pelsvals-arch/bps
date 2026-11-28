from betdash.models.trainer import FEATURES_VERSION


def test_features_version_is_bumped_after_feature_changes():
    assert FEATURES_VERSION == "baseline-v2"
