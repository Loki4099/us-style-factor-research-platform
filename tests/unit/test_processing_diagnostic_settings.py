from __future__ import annotations

import pytest
from pydantic import ValidationError

from style_rotation.experiment.diagnostics.settings import (
    DiagnosticPerformanceTarget,
    ProcessingDiagnosticSettings,
    default_processing_diagnostic_settings,
)


def test_code_defaults_bound_automatic_probe_and_bundle_resources() -> None:
    settings = default_processing_diagnostic_settings()

    assert settings.worker_concurrency == 1
    assert settings.main_runtime_regression_percent_max == 5
    assert settings.automatic_probe_limits.maximum_intermediate_nodes == 32
    assert settings.automatic_probe_limits.maximum_intermediate_values == 5_000_000
    assert settings.node_bundle.maximum_node_columns_per_chunk == 32


def test_explicit_runtime_override_does_not_mutate_the_code_default() -> None:
    default = default_processing_diagnostic_settings()
    overridden = default.model_copy(update={"worker_concurrency": 2})

    assert overridden.worker_concurrency == 2
    assert overridden != default
    assert default.worker_concurrency == 1


def test_runtime_settings_reject_duplicate_performance_scenarios() -> None:
    target = DiagnosticPerformanceTarget(
        scenario="representative",
        cold_wall_seconds_max=15,
        warm_wall_seconds_max=3,
        additional_peak_rss_bytes_max=314_572_800,
    )

    with pytest.raises(ValidationError, match="performance scenarios must be unique"):
        ProcessingDiagnosticSettings(performance_targets=(target, target))
