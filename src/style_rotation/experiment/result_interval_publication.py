from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from typing import Any, cast

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.config.result_product_optimization import (
    ResultIntervalDiagnosticPolicy,
    load_result_interval_policy,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.performance import IntervalPerformance
from style_rotation.experiment.result_interval_diagnostics import (
    FrozenNormalizedNavPoint,
    ResultIntervalDiagnostic,
    calculate_result_interval_diagnostic,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput


@dataclass(frozen=True, slots=True)
class ResultIntervalDiagnosticPublication:
    result_interval_diagnostic_id: uuid.UUID
    artifact_id: uuid.UUID
    result_evidence_snapshot_id: uuid.UUID
    diagnostic_fingerprint: str
    diagnostic_document: dict[str, Any]
    reused: bool


class ResultIntervalDiagnosticPublicationService:
    """Attach one immutable four-window diagnostic to one frozen Result Evidence."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self, result_evidence_snapshot_id: uuid.UUID
    ) -> ResultIntervalDiagnosticPublication:
        existing = self._existing(result_evidence_snapshot_id)
        if existing is not None:
            return existing
        policy = load_result_interval_policy()
        with self._engine.connect() as connection:
            frozen = self._load_frozen_context(connection, result_evidence_snapshot_id)
            reserve_returns = self._load_reserve_returns(connection, frozen)
        document = build_result_interval_diagnostic_document(
            result_document=cast(dict[str, Any], frozen["result_document"]),
            reserve_returns=reserve_returns,
            as_of_date=frozen["effective_end"],
            policy=policy,
        )
        semantic = {
            "contract_version": "v0.23.0",
            "result_evidence_fingerprint": frozen["evidence_fingerprint"],
            "source_result_fingerprint": frozen["result_fingerprint"],
            "evaluation_context_fingerprint": frozen["context_fingerprint"],
            "reserve_dataset_fingerprint": frozen["reserve_dataset_fingerprint"],
            "methodology_fingerprint": policy.fingerprint,
            "diagnostic": document,
        }
        fingerprint = sha256_hexdigest(semantic)
        document["diagnostic_fingerprint"] = fingerprint
        diagnostic_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"bird:v0.23:result-interval-diagnostic:{fingerprint}"
        )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_result_interval_diagnostic",
            artifact_key=fingerprint,
            version_number=1,
            semantic_payload=semantic,
            content_payload=document,
            dependencies=(
                DependencyInput(frozen["evidence_artifact_id"], "result_evidence", 0),
                DependencyInput(frozen["source_result_artifact_id"], "source_result", 0),
                DependencyInput(frozen["evaluation_artifact_id"], "evaluation_context", 0),
                DependencyInput(frozen["reserve_dataset_artifact_id"], "reserve_dataset", 0),
            ),
            reason="publish immutable current Result interval diagnostic",
            draft_writer=partial(
                self._write,
                diagnostic_id=diagnostic_id,
                result_evidence_snapshot_id=result_evidence_snapshot_id,
                source_result_artifact_id=frozen["source_result_artifact_id"],
                portfolio_evaluation_data_context_id=frozen[
                    "portfolio_evaluation_data_context_id"
                ],
                reserve_dataset_publication_id=frozen["reserve_dataset_publication_id"],
                methodology_key=policy.methodology_key,
                methodology_fingerprint=policy.fingerprint,
                as_of_date=frozen["effective_end"],
                fingerprint=fingerprint,
                document=document,
            ),
            deterministic_artifact_id=True,
        )
        if publication.reused:
            reused = self._existing(result_evidence_snapshot_id)
            if reused is None:
                raise ValueError("Reused interval diagnostic Artifact has no diagnostic row")
            return reused
        return ResultIntervalDiagnosticPublication(
            diagnostic_id,
            publication.artifact_id,
            result_evidence_snapshot_id,
            fingerprint,
            document,
            False,
        )

    def _existing(
        self, result_evidence_snapshot_id: uuid.UUID
    ) -> ResultIntervalDiagnosticPublication | None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        """
                        SELECT diagnostic.*,artifact.status
                          FROM experiment.v023_result_interval_diagnostic diagnostic
                          JOIN lineage.artifact artifact
                            ON artifact.artifact_id=diagnostic.artifact_id
                         WHERE diagnostic.result_evidence_snapshot_id=:evidence
                        """
                    ),
                    {"evidence": result_evidence_snapshot_id},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        if row["status"] != "published":
            raise ValueError("Result interval diagnostic Artifact is not published")
        return ResultIntervalDiagnosticPublication(
            row["result_interval_diagnostic_id"],
            row["artifact_id"],
            row["result_evidence_snapshot_id"],
            row["diagnostic_fingerprint"],
            cast(dict[str, Any], row["diagnostic_document"]),
            True,
        )

    @staticmethod
    def _load_frozen_context(
        connection: Connection, result_evidence_snapshot_id: uuid.UUID
    ) -> RowMapping:
        row = (
            connection.execute(
                text(
                    """
                    SELECT evidence.artifact_id AS evidence_artifact_id,
                           evidence.evidence_fingerprint,
                           result.artifact_id AS source_result_artifact_id,
                           result.result_fingerprint,result.result_document,
                           result.effective_end,
                           context.portfolio_evaluation_data_context_id,
                           context.artifact_id AS evaluation_artifact_id,
                           context.context_fingerprint,
                           context.reserve_dataset_publication_id,
                           context.reserve_dataset_artifact_id,
                           reserve_dataset_artifact.semantic_fingerprint
                             AS reserve_dataset_fingerprint
                      FROM experiment.v022_result_evidence_snapshot evidence
                      JOIN lineage.artifact evidence_artifact
                        ON evidence_artifact.artifact_id=evidence.artifact_id
                       AND evidence_artifact.status='published'
                      JOIN experiment.v022_portfolio_cell_runtime_result result
                        ON result.artifact_id=evidence.result_artifact_id
                      JOIN lineage.artifact result_artifact
                        ON result_artifact.artifact_id=result.artifact_id
                       AND result_artifact.status='published'
                      JOIN experiment.v022_portfolio_cell_work_spec spec
                        ON spec.graph_work_item_id=result.graph_work_item_id
                      JOIN experiment.v022_portfolio_evaluation_data_context context
                        ON context.portfolio_evaluation_data_context_id=
                           spec.portfolio_evaluation_data_context_id
                      JOIN data.dataset_publication publication
                        ON publication.dataset_publication_id=
                           context.reserve_dataset_publication_id
                      JOIN lineage.artifact reserve_dataset_artifact
                        ON reserve_dataset_artifact.artifact_id=
                           context.reserve_dataset_artifact_id
                       AND reserve_dataset_artifact.status='published'
                     WHERE evidence.result_evidence_snapshot_id=:evidence
                    """
                ),
                {"evidence": result_evidence_snapshot_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise LookupError(
                f"Current Result Evidence not found: {result_evidence_snapshot_id}"
            )
        return row

    @staticmethod
    def _load_reserve_returns(
        connection: Connection, frozen: RowMapping
    ) -> dict[date, Decimal]:
        rows = connection.execute(
            text(
                """
                SELECT interval_end,accrual_factor
                  FROM data.reserve_return
                 WHERE dataset_publication_id=:dataset
                 ORDER BY interval_start,interval_end
                """
            ),
            {"dataset": frozen["reserve_dataset_publication_id"]},
        ).mappings()
        return {
            row["interval_end"]: Decimal(row["accrual_factor"]) - Decimal(1)
            for row in rows
        }

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        diagnostic_id: uuid.UUID,
        result_evidence_snapshot_id: uuid.UUID,
        source_result_artifact_id: uuid.UUID,
        portfolio_evaluation_data_context_id: uuid.UUID,
        reserve_dataset_publication_id: uuid.UUID,
        methodology_key: str,
        methodology_fingerprint: str,
        as_of_date: date,
        fingerprint: str,
        document: dict[str, Any],
    ) -> None:
        connection.execute(
            text(
                """
                INSERT INTO experiment.v023_result_interval_diagnostic (
                  result_interval_diagnostic_id,artifact_id,
                  result_evidence_snapshot_id,source_result_artifact_id,
                  portfolio_evaluation_data_context_id,
                  reserve_dataset_publication_id,methodology_key,
                  methodology_fingerprint,as_of_date,diagnostic_fingerprint,
                  diagnostic_document
                ) VALUES (
                  :id,:artifact,:evidence,:result,:context,:reserve,:methodology,
                  :methodology_fingerprint,:as_of,:fingerprint,CAST(:document AS jsonb)
                )
                """
            ),
            {
                "id": diagnostic_id,
                "artifact": artifact_id,
                "evidence": result_evidence_snapshot_id,
                "result": source_result_artifact_id,
                "context": portfolio_evaluation_data_context_id,
                "reserve": reserve_dataset_publication_id,
                "methodology": methodology_key,
                "methodology_fingerprint": methodology_fingerprint,
                "as_of": as_of_date,
                "fingerprint": fingerprint,
                "document": json.dumps(document, ensure_ascii=False),
            },
        )


def build_result_interval_diagnostic_document(
    *,
    result_document: dict[str, Any],
    reserve_returns: dict[date, Decimal],
    as_of_date: date,
    policy: ResultIntervalDiagnosticPolicy,
) -> dict[str, Any]:
    strategy = _parse_path(result_document, "net_path")
    benchmark = _parse_path(result_document, "benchmark_net_path")
    windows: list[dict[str, Any]] = []
    for window in policy.windows:
        diagnostic = calculate_result_interval_diagnostic(
            strategy_path=strategy,
            benchmark_path=benchmark,
            reserve_returns=reserve_returns,
            template_key=window.window_key,
            as_of_date=as_of_date,
        )
        windows.append(_serialize_diagnostic(diagnostic, window.initialization_policy))
    return {
        "schema_version": "v0.23.result_interval_diagnostic_bundle.v1",
        "diagnostic_fingerprint": None,
        "methodology_key": policy.methodology_key,
        "methodology_fingerprint": policy.fingerprint,
        "as_of_date": as_of_date.isoformat(),
        "source_path_basis": policy.source_path_basis,
        "risk_free_basis": policy.risk_free_basis,
        "windows": windows,
    }


def _parse_path(
    document: dict[str, Any], key: str
) -> tuple[FrozenNormalizedNavPoint, ...]:
    raw = document.get(key)
    if not isinstance(raw, list):
        raise ValueError(f"Frozen Result {key} is absent")
    return tuple(
        FrozenNormalizedNavPoint(
            date.fromisoformat(cast(str, item["session_date"])),
            Decimal(cast(str, item["normalized_value"])),
        )
        for item in raw
    )


def _serialize_diagnostic(
    diagnostic: ResultIntervalDiagnostic, initialization_policy: str
) -> dict[str, Any]:
    interval = diagnostic.interval
    return {
        "window_key": interval.template_key,
        "initialization_policy": initialization_policy,
        "availability_status": interval.availability_status,
        "exclusion_reason": interval.exclusion_reason,
        "requested_start": interval.requested_start.isoformat(),
        "requested_end": interval.requested_end.isoformat(),
        "resolved_start": (
            interval.resolved_start.isoformat() if interval.resolved_start else None
        ),
        "resolved_end": interval.resolved_end.isoformat() if interval.resolved_end else None,
        "normalization_nav_date": (
            interval.normalization_nav_date.isoformat()
            if interval.normalization_nav_date
            else None
        ),
        "observation_count": len(diagnostic.strategy_series),
        "strategy": _serialize_performance(diagnostic.strategy),
        "benchmark": _serialize_performance(diagnostic.benchmark),
        "relative": _serialize_performance(diagnostic.relative),
    }


def _serialize_performance(
    performance: IntervalPerformance | None,
) -> dict[str, Any] | None:
    if performance is None:
        return None
    return {
        "observation_count": performance.observation_count,
        "quality_status": performance.quality_status,
        "metrics": {
            key: {
                "value": str(metric.value) if metric.value is not None else None,
                "value_status": "defined" if metric.value is not None else "undefined",
                "reason_code": metric.reason_code,
                "observation_count": metric.observation_count,
            }
            for key, metric in performance.metrics.items()
        },
    }
