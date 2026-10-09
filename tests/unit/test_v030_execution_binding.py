from copy import deepcopy

import pytest

from style_rotation.product.execution_binding import migrate_configuration


def test_migration_changes_only_explicit_source_channels_not_formulas():
    old = dict(
        framework_selection=dict(
            investment=dict(activation_channel="production_us_stock_sp500_current"),
            branches=[
                dict(
                    factor="mom12_7", model="ridge", timing=dict(threshold=0.5), frequency="weekly"
                )
            ],
        ),
        maximum_signal_age_days=10,
        signed_evidence=dict(hash="abc"),
    )
    frozen = deepcopy(old)
    new = migrate_configuration(old)
    assert old == frozen
    assert (
        new["framework_selection"]["investment"]["activation_channel"]
        == "research_us_stock_sp500_historical"
    )
    assert new["framework_selection"]["branches"] == old["framework_selection"]["branches"]
    assert new["signed_evidence"] == old["signed_evidence"]
    assert migrate_configuration(new) == new


def test_nonframework_product_is_not_silently_reinterpreted():
    with pytest.raises(ValueError, match="requires_framework_product"):
        migrate_configuration(dict(old_model="rotation"))
