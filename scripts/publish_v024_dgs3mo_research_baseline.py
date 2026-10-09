"""Publish free FRED DGS3MO data and atomically add it to research Asset Pools."""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.request import Request, urlopen

from sqlalchemy import select

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.baseline import (
    DatasetAssessment,
    QualifiedImportManifest,
    ResearchAssetBinding,
    ResearchAssetStateRow,
    RevisionInput,
    V024BaselineRepository,
)
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.rates import parse_fred_rate_payload
from style_rotation.data.revision.contracts import publish_dataset_revision
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import V024_METADATA

_GATE = V024_METADATA.tables["data.quality_gate_assessment"]


def main() -> int:
    args = _parser().parse_args()
    now = datetime.now(UTC)
    endpoint = (
        "https://fred.stlouisfed.org/graph/fredgraph.csv"
        f"?id=DGS3MO&cosd={args.start.isoformat()}&coed={args.end.isoformat()}"
    )
    request = Request(endpoint, headers={"User-Agent": "MigratoryBird-v0.24/1.0"})
    with urlopen(request, timeout=60) as response:  # noqa: S310 - fixed HTTPS host
        payload = response.read()
    if not payload:
        raise ValueError("FRED DGS3MO response is empty")

    output_root = args.output_root.resolve()
    content_hash = hashlib.sha256(payload).hexdigest()
    raw_path = output_root / "raw" / f"{content_hash}.csv"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_bytes(payload)
    frame = parse_fred_rate_payload(
        payload,
        series_key="dgs3mo_daily",
        provider_series_id="DGS3MO",
    )
    contract = DataContractsCatalog.model_validate_json(
        args.contract.read_text(encoding="utf-8")
    )
    dataset = next(item for item in contract.datasets if item.key == "reference_rate_observation")
    cleaning = next(item for item in contract.cleaning if item.key == "fred_rate_observation")
    qualified = QualifiedImportManifest(
        source_system_key="fred_public_csv",
        source_release_key=f"dgs3mo:{content_hash}",
        source_schema_fingerprint=sha256_hexdigest(
            {"columns": list(frame.reset_index().columns), "provider_series_id": "DGS3MO"}
        ),
        extraction_fingerprint=sha256_hexdigest(
            {"endpoint": endpoint, "content_hash": content_hash}
        ),
        extracted_at=now,
        knowledge_cutoff_at=now,
        media_type="text/csv",
        byte_count=len(payload),
        row_count=len(frame),
        object_uri=raw_path.relative_to(output_root).as_posix(),
        content_hash=content_hash,
        reconciliation_document={
            "series": "DGS3MO",
            "missing_markers": "preserved_as_null",
            "available_date": "observation_date_plus_one_calendar_day",
        },
        approval_document={
            "review_status": "approved",
            "reviewed_by": "MigratoryBird-v0.24 deterministic publication gate",
            "provider_raw_claim": False,
            "provider_pit_claim": False,
            "known_limitations": [
                "free public FRED CSV",
                "publication timestamps are conservatively represented by next-day availability",
            ],
        },
    )
    engine = create_postgres_engine(args.database_url)
    repository = V024BaselineRepository(engine)
    import_id = repository.record_qualified_import(qualified, payload_path=raw_path)
    manifest = publish_dataset_revision(
        object_root=output_root / "objects",
        manifest_root=output_root / "manifests",
        dataset_key="reference_rate_observation",
        domain="reference_rate_observation",
        subject_identity="series_key",
        time_axis="observation_date",
        availability_axis="available_date",
        frame=frame,
        generation_fingerprint=sha256_hexdigest(
            {"qualified_import": qualified.semantic_fingerprint, "parser": "fred_rate_v0.24"}
        ),
        schema_fingerprint=sha256_hexdigest(dataset.model_dump(mode="json")),
        cleaning_version_fingerprint=sha256_hexdigest(cleaning.model_dump(mode="json")),
        source_identity_by_subject={"dgs3mo_daily": (content_hash,)},
    )
    revision_id = repository.publish_dataset_revision(
        manifest,
        knowledge_cutoff_at=now,
        inputs=(
            RevisionInput(
                input_kind="qualified_import_snapshot",
                input_id=import_id,
                input_fingerprint=qualified.content_hash,
                role="fred_dgs3mo_csv",
                ordinal=0,
            ),
        ),
    )
    quality = assess_dataset_revision(manifest=manifest, frame=frame.reset_index())
    if quality.blocker_count:
        raise ValueError("DGS3MO Dataset failed its v0.24 quality gate")
    policy_key = "dgs3mo_research_available_rate_v1"
    policy_fingerprint = sha256_hexdigest(
        {
            "series_key": "dgs3mo_daily",
            "selection": "latest_available_at_interval_start",
            "warning_after_calendar_days": 5,
            "block_after_calendar_days": 10,
            "day_count": "ACT/365",
        }
    )
    assessment_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"MigratoryBird-v0.24:dataset-assessment:{revision_id}:research_backtest:{policy_fingerprint}",
    )
    repository.record_dataset_assessment(
        DatasetAssessment(
            quality_assessment_id=assessment_id,
            dataset_revision_id=revision_id,
            usage_profile="research_backtest",
            policy_key=policy_key,
            policy_fingerprint=policy_fingerprint,
            admission_status="passed",
            blocker_count=0,
            finding_document={
                "status": quality.status,
                "warnings": quality.warning_count,
                "findings": [asdict(item) for item in quality.findings],
            },
            disclosure_document={
                "source": "FRED DGS3MO free public CSV",
                "availability_policy": "observation_date_plus_one_calendar_day",
                "no_synthetic_fill": True,
            },
            assessed_at=now,
        )
    )

    from style_rotation.data.rate_publication import publish_rate_location

    publish_rate_location(
        engine, args.data_root or output_root, output_root,
        revision_id, manifest.revision_fingerprint,
    )
    asset_pools = AssetPoolService(engine)
    activated: dict[str, str] = {}
    channels = () if args.dataset_only else (
        "research_us_etf_exact20",
        "research_us_stock_sp500_historical",
    )
    for channel in channels:
        pool = asset_pools.resolve(profile="research_backtest", activation_channel=channel)
        benchmark = pool.binding("benchmark_market")
        bindings = [
            ResearchAssetBinding(
                dataset_role=item.dataset_role,
                data_category=item.data_category,
                dataset_key=item.dataset_key,
                dataset_revision_id=item.dataset_revision_id,
                quality_assessment_id=item.quality_assessment_id,
            )
            for item in pool.bindings
            if item.dataset_role not in {"equal_weight_benchmark", "treasury_3mo"}
        ]
        bindings.extend(
            (
                ResearchAssetBinding(
                    dataset_role="equal_weight_benchmark",
                    data_category=benchmark.data_category,
                    dataset_key=benchmark.dataset_key,
                    dataset_revision_id=benchmark.dataset_revision_id,
                    quality_assessment_id=benchmark.quality_assessment_id,
                ),
                ResearchAssetBinding(
                    dataset_role="treasury_3mo",
                    data_category="rate_observation",
                    dataset_key="reference_rate_observation",
                    dataset_revision_id=revision_id,
                    quality_assessment_id=assessment_id,
                ),
            )
        )
        asset_states = tuple(
            ResearchAssetStateRow(
                security_sid=item.security_sid,
                listing_sid=item.listing_sid,
                effective_from=item.effective_from,
                effective_to=item.effective_to,
                reason_codes=item.reason_codes,
                is_member=item.is_member,
                has_usable_market_data=item.has_usable_market_data,
                is_tradable=item.is_tradable,
                valuation_state=item.valuation_state,
            )
            for item in pool.asset_states
            if item.effective_from is not None and item.effective_to is not None
        )
        with engine.connect() as connection:
            disclosure = connection.scalar(
                select(_GATE.c.disclosure_document).where(
                    _GATE.c.quality_gate_id == pool.quality_gate_id
                )
            )
        publication = repository.publish_research_asset_pool(
            universe_definition_id=pool.universe_definition_id,
            membership_revision_id=pool.membership_revision_id,
            bindings=tuple(bindings),
            asset_states=asset_states,
            knowledge_cutoff_at=now,
            coverage_start=pool.coverage_start,
            coverage_end=pool.coverage_end,
            disclosure_document={
                **dict(disclosure or {}),
                "defense_inputs": {
                    "rsp": "equal_weight_benchmark role projected to v024:rsp",
                    "spy": "benchmark_market role projected to v024:spy",
                    "cash_rate": "treasury_3mo role bound to dgs3mo_daily",
                },
            },
            activation_channel=channel,
            quality_policy_key="research_asset_pool_with_defense_inputs_v1",
        )
        repository.compare_and_swap_asset_pool_head(
            usage_profile="research_backtest",
            activation_channel=channel,
            asset_pool_revision_id=publication.asset_pool_revision_id,
            expected_generation=pool.head_generation,
            activated_at=now,
        )
        activated[channel] = str(publication.asset_pool_revision_id)

    print(
        json.dumps(
            {
                "status": "published",
                "dataset_revision_id": str(revision_id),
                "quality_assessment_id": str(assessment_id),
                "revision_fingerprint": manifest.revision_fingerprint,
                "coverage_start": manifest.coverage_start.isoformat(),
                "coverage_end": manifest.coverage_end.isoformat(),
                "asset_pool_revisions": activated,
            },
            sort_keys=True,
        )
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--dataset-only", action="store_true",
                        help="Publish immutable rate data without changing research pool heads.")
    parser.add_argument(
        "--contract",
        type=Path,
        default=Path("v0.24/catalogs/data_contracts.v0.24.0.json"),
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("data/v024/reference-rate"),
    )
    parser.add_argument("--data-root", type=Path, help="Shared consumer object root")
    parser.add_argument("--start", type=date.fromisoformat, default=date(1981, 9, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
