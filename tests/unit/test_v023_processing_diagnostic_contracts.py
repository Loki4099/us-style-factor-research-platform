from __future__ import annotations

import pytest
from pydantic import ValidationError

from style_rotation.v023.processing_diagnostic_contracts import (
    ProcessingDiagnosticPolicy,
    load_processing_diagnostic_policy,
)


def test_frozen_processing_diagnostic_policy_loads_with_bounded_auto_probes() -> None:
    policy = load_processing_diagnostic_policy()

    assert policy.worker_concurrency == 1
    assert policy.main_runtime_regression_percent_max == 5
    assert policy.automatic_probe_budget.maximum_intermediate_nodes == 32
    assert policy.bundle_policy.maximum_node_columns_per_chunk == 32
    assert policy.bundle_policy.terminal_storage == "reference_base_factor_materialization"
    assert "context_constant_across_assets" in policy.reason_codes
    assert len(policy.fingerprint) == 64


def test_processing_diagnostic_policy_keeps_job_and_read_model_states_separate() -> None:
    policy = load_processing_diagnostic_policy()

    assert "completed" in policy.job_states
    assert "available" not in policy.job_states
    assert "available" in policy.availability_states
    assert "completed" not in policy.availability_states


def test_processing_diagnostic_policy_rejects_duplicate_reason_codes() -> None:
    document = load_processing_diagnostic_policy().model_dump(mode="json")
    document["reason_codes"].append(document["reason_codes"][0])

    with pytest.raises(ValidationError, match="reason codes must be unique"):
        ProcessingDiagnosticPolicy.model_validate(document)

