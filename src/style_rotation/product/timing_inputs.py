"""Read a timing anchor from ordinary per-Security Factor materialization."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pandas as pd

from style_rotation.catalog.products import ProductRegistry
from style_rotation.catalog.research_contract_types import (
    MarketTimingInputBindingSeed,
    MarketTimingMethodSeed,
)
from style_rotation.catalog.research_methods import ResearchMethodRegistry
from style_rotation.config.contract_release import load_contract_release
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.materialization import FactorMaterializationResult, load_factor_dataset
from style_rotation.product.timing import ProductTimingConfiguration, TimingProductError
from style_rotation.strategy.market_timing import TimingObservation
from style_rotation.strategy.timing_runtime import MarketTimingStream, evaluate_market_timing_stream


def configuration_from_candidate(
    manifest_path: Path,
    *,
    candidate_key: str,
    product_version_id: UUID,
    anchor_security_sid: UUID,
    history_start_session: date,
) -> ProductTimingConfiguration:
    """Resolve exact frozen candidate semantics from the validated five-component release.

    The caller resolves the Security SID from pinned asset data, which the Factor
    adapter verifies again. This creates no deployment and never changes current_release.
    """
    release = load_contract_release(manifest_path)
    paths = {
        component.kind: manifest_path.parent / component.path for component in release.components
    }
    products = ProductRegistry.model_validate_json(paths["products"].read_bytes())
    methods = ResearchMethodRegistry.model_validate_json(paths["research_methods"].read_bytes())
    candidates = [
        item for item in products.deployment_candidates if item.product_key == candidate_key
    ]
    if len(candidates) != 1 or candidates[0].timing is None:
        raise TimingProductError("candidate_has_no_registered_timing_overlay")
    candidate = candidates[0]
    timing = candidate.timing
    assert timing is not None
    method = next(
        item for item in methods.market_timing_methods if item.method_key == timing.method_key
    )
    return ProductTimingConfiguration(
        product_version_id=product_version_id,
        contract_release_sha256=sha256(manifest_path.read_bytes()).hexdigest(),
        method=method,
        factor_definition_id=timing.factor_definition_id,
        anchor_security=timing.anchor_security,
        anchor_security_sid=anchor_security_sid,
        history_start_session=history_start_session,
        parent_source="cross_sectional",
        parent_schedule=candidate.parent.frequency,
        parent_configuration_fingerprint=sha256_hexdigest(candidate.parent.model_dump(mode="json")),
    )


@dataclass(frozen=True)
class TimingFactorInput:
    method: MarketTimingMethodSeed
    factor_definition_id: str
    anchor_security: str
    anchor_security_sid: UUID


def product_timing_stream_from_factors(
    configuration: ProductTimingConfiguration | TimingFactorInput,
    factors: FactorMaterializationResult,
    *,
    decision_cutoffs: Mapping[date, datetime],
) -> MarketTimingStream:
    """Pin the published revision; never define or recompute an asset-bound Factor.

    Require an explicit daily row, including null readiness values. Missing rows are
    ingestion failures, not a license to invent a neutral observation.
    """
    matches = {
        state.security_sid
        for state in factors.context.security_asset_states
        if state.security_key == configuration.anchor_security
    }
    if matches != {configuration.anchor_security_sid}:
        raise TimingProductError("timing_anchor_does_not_match_pinned_security_identity")
    publication = factors.dataset(
        "factor_value_daily", definition_id=configuration.factor_definition_id
    )
    values = load_factor_dataset(factors, "factor_value_daily")
    values = values.loc[
        values["factor_definition_id"].eq(configuration.factor_definition_id)
        & values["security_sid"].astype(str).eq(str(configuration.anchor_security_sid))
    ].copy()
    values["session_date"] = pd.to_datetime(values["session_date"]).dt.date
    if values.duplicated("session_date").any():
        raise TimingProductError("timing_factor_has_duplicate_anchor_rows")
    by_date = values.set_index("session_date")
    observations: list[TimingObservation] = []
    for session, cutoff in sorted(decision_cutoffs.items()):
        if session not in by_date.index:
            raise TimingProductError("timing_factor_daily_row_is_absent")
        row = by_date.loc[session]
        known_at = pd.Timestamp(row["known_at"])
        if pd.isna(known_at):
            raise TimingProductError("timing_factor_known_at_is_absent")
        value = row["value"]
        observations.append(
            TimingObservation(
                session_date=session,
                known_at=known_at.to_pydatetime(),
                decision_cutoff=cutoff,
                raw_value=None if pd.isna(value) else float(value),
            )
        )
    binding = MarketTimingInputBindingSeed(
        scope="MARKET",
        factor_definition_id=configuration.factor_definition_id,
        anchor_security=configuration.anchor_security,
        factor_series_revision_id=str(publication.dataset_revision_id),
    )
    return evaluate_market_timing_stream(binding, configuration.method.rule, observations)
