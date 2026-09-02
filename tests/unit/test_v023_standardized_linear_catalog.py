from __future__ import annotations

from pathlib import Path

from style_rotation.catalog.runtime import load_catalog_release

MANIFEST = Path(
    "v0.23/catalogs/current/releases/catalog_release.current-v0.23.1.json"
)


def test_current_linear_families_use_new_append_only_capacity_versions_and_presets() -> None:
    catalog = load_catalog_release(MANIFEST).bundle.aggregation
    families = {item.family_key: item for item in catalog.families}

    ols = families["ols_cross_sectional_regression"]
    ridge = families["ridge_cross_sectional_regression"]
    # Production already contains an unrelated Ridge family v2.  The current
    # semantics therefore advance Ridge to v3 rather than rewriting that
    # immutable identity; OLS can use its still-free v2 identity.
    assert ols.version_number == 2
    assert ridge.version_number == 3
    assert ols.maximum_inputs == ridge.maximum_inputs == 256
    assert {item.preset_key for item in ols.training_presets} == {
        "expanding_daily_ols_v1",
        "expanding_daily_ols_standardized_v2",
    }
    assert {item.preset_key for item in ridge.training_presets} == {
        "expanding_daily_ridge_alpha1_v1",
        "expanding_daily_ridge_alpha1_standardized_v2",
    }
    standardized = next(
        item
        for item in ridge.training_presets
        if item.preset_key == "expanding_daily_ridge_alpha1_standardized_v2"
    )
    assert standardized.semantics["preprocessing_key"] == "standard_score_train_fold_v1"
    assert standardized.semantics["standardization_ddof"] == 0
