from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

from style_rotation.experiment.diagnostics.calculations import (
    ProcessingNodeDiagnosticPeriod,
    ProcessingNodeDiagnosticSummary,
)
from style_rotation.v023.processing_diagnostic_publication import (
    ProcessingDiagnosticContext,
    write_periodic_diagnostic_payload,
)


def _summary() -> ProcessingNodeDiagnosticSummary:
    return ProcessingNodeDiagnosticSummary(
        node_fingerprint="a" * 64,
        metric_family="continuous",
        eligible=True,
        reason_code=None,
        expected_count=4,
        observed_count=4,
        coverage_ratio=1.0,
        missing_rate=0.0,
        constant_period_rate=0.0,
        value_mean=1.5,
        value_std=1.0,
        value_skewness=0.0,
        value_excess_kurtosis=0.0,
        mean_rank_ic=1.0,
        median_rank_ic=1.0,
        positive_ic_ratio=1.0,
        ic_information_ratio=None,
        direction_adjusted_mean_rank_ic=None,
        mean_top_bottom_return_spread=0.1,
        activity_rate=None,
        mean_conditional_return=None,
        periods=(
            ProcessingNodeDiagnosticPeriod(
                decision_date=date(2026, 1, 2),
                expected_count=4,
                observed_count=4,
                coverage_ratio=1.0,
                rank_ic=1.0,
                rank_ic_reason_code=None,
                top_bottom_return_spread=0.1,
                activity_rate=None,
                conditional_return=None,
            ),
        ),
    )


def test_periodic_diagnostics_are_one_content_addressed_sidecar(tmp_path: Path) -> None:
    context = ProcessingDiagnosticContext(
        result_artifact_id=uuid.UUID(int=1),
        construction_snapshot_id=uuid.UUID(int=2),
        definition_id="qlib.v0_9_7.KMID",
        dataset_publication_id=uuid.UUID(int=3),
        calculation_context_fingerprint="b" * 64,
        evaluation_context_fingerprint="c" * 64,
        frequency="weekly",
        target_artifact_id=uuid.UUID(int=4),
        metric_engine_version="v0.23.node-metrics.v1",
        coverage_start=date(2026, 1, 2),
        coverage_end=date(2026, 1, 2),
        requested_node_fingerprints=("a" * 64,),
        completed_node_fingerprints=("a" * 64,),
    )

    first = write_periodic_diagnostic_payload(
        root=tmp_path, context=context, summaries=(_summary(),)
    )
    second = write_periodic_diagnostic_payload(
        root=tmp_path, context=context, summaries=(_summary(),)
    )

    assert first == second
    assert first.row_count == 1
    assert first.node_count == 1
    assert len(list(tmp_path.glob("*/*.parquet"))) == 1
