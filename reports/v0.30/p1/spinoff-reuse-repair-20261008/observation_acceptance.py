"""QA-only verdict for repeated source observations; no runtime side effects."""

PRODUCT_COUNTS = ("product.recommendation", "product.rolling_backtest", "ops.product_run")


def assess_observation(before, after, *, recommendations_current, backtests_current):
    """A source observation may reuse a release or publish new evidence.

    A changed fact is outside this unchanged-fact test, never a successful reuse.
    Required snapshot keys are accessed directly so incomplete evidence fails closed.
    """
    new_raw = after["counts"]["data.source_snapshot"] > before["counts"]["data.source_snapshot"]
    unchanged = all(before[k] == after[k] for k in ("prices", "status"))
    no_recompute = before["compute_attempts"] == after["compute_attempts"] and all(
        before["counts"][k] == after["counts"][k] for k in PRODUCT_COUNTS
    )
    current = recommendations_current is True and backtests_current is True
    passed = new_raw and unchanged and no_recompute and current
    failures = []
    if not new_raw:
        failures.append("no_new_raw_observation")
    if not unchanged:
        failures.append("facts_changed_requires_separate_validation")
    if not no_recompute:
        failures.append("effective_compute_or_outputs_changed")
    if not current:
        failures.append("products_not_current")
    return {
        "no_effective_recompute": no_recompute,
        "facts_unchanged": unchanged,
        "new_source_release": before["pools"] != after["pools"],
        "new_raw_observation": new_raw,
        "passed": passed,
        "failure_reasons": failures,
        "assessment_scope": "unchanged_price_and_status_observation_reuse",
    }
