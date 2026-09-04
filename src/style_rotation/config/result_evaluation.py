from __future__ import annotations

from style_rotation.catalog.research_methods import (
    ResultEvaluationPolicySeed,
    current_research_method_registry,
)


def current_result_evaluation_policy() -> ResultEvaluationPolicySeed:
    """Return evaluation semantics from the sole active method contract."""

    return current_research_method_registry().result_evaluation
