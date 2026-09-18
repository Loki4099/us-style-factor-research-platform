"""Full catalog research validation using read-only formal data and a local VIX package.

The local boundary is acceptance-only; it never publishes a pool head or invents a
production quality assessment. Candidate identities are explicitly local receipts.
"""

from __future__ import annotations

import csv
import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pandas as pd
from accept_v026_factor_data import LocalPublisher
from sqlalchemy import create_engine

from style_rotation.catalog.strategy_framework import InvestmentSelection, SubjectSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolDatasetBinding, AssetPoolService
from style_rotation.data.revision.contracts import (
    load_dataset_revision_manifest,
    resolve_dataset_revision,
)
from style_rotation.experiment.run_context import RunContextService
from style_rotation.factor.catalog_details import factor_catalog_detail
from style_rotation.factor.catalog_queries import search_catalog
from style_rotation.factor.data_access import CatalogFactorDataService
from style_rotation.factor.input import build_factor_runtime_inputs
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import FactorRegistry
from style_rotation.factor.materialization import FactorMaterializationService

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.26/s4-catalog-smoke"
REFERENCE = ROOT / "reports/v0.26/s4-reference-data"


class LocalReferenceBoundary:
    def __init__(self, original):
        self.original = original
        self.receipt = json.loads((REFERENCE / "summary.json").read_text(encoding="utf-8"))
        if self.receipt["quality"]["blocker_count"]:
            raise ValueError("candidate_reference_quality_blocked")
        self.manifest = load_dataset_revision_manifest(
            REFERENCE / "manifests" / (self.receipt["revision_fingerprint"] + ".json")
        )
        self.active = original.list_active(profile="research_backtest")
        self.pools = {}
        for active in self.active:
            pool = original.resolve(
                profile=active.profile,
                activation_channel=active.activation_channel,
                asset_pool_revision_id=active.asset_pool_revision_id,
            )
            if pool.universe_key == "sp500_historical_free_research":
                identity = sha256_hexdigest(
                    {
                        "formal_pool": pool.release_fingerprint,
                        "local_reference": self.manifest.revision_fingerprint,
                    }
                )
                binding = AssetPoolDatasetBinding(
                    dataset_role="implied_volatility",
                    data_category="daily_reference_market_observation",
                    dataset_key="reference_market_daily",
                    dataset_revision_id=uuid5(
                        NAMESPACE_URL, "local-validation:" + self.manifest.revision_fingerprint
                    ),
                    revision_fingerprint=self.manifest.revision_fingerprint,
                    quality_assessment_id=uuid5(
                        NAMESPACE_URL, "local-validation-quality:" + identity
                    ),
                    coverage_start=self.manifest.coverage_start,
                    coverage_end=self.manifest.coverage_end,
                )
                pool = replace(
                    pool,
                    asset_pool_revision_id=uuid5(NAMESPACE_URL, "local-pool:" + identity),
                    release_fingerprint=identity,
                    bindings=tuple(
                        b for b in pool.bindings if b.dataset_role != binding.dataset_role
                    )
                    + (binding,),
                )
            self.pools[pool.activation_channel] = pool

    def resolve(self, *, profile, activation_channel, asset_pool_revision_id=None):
        pool = self.pools[activation_channel]
        if profile != pool.profile or asset_pool_revision_id not in (
            None,
            pool.asset_pool_revision_id,
        ):
            raise ValueError("local_validation_pool_identity_mismatch")
        return pool

    def list_active(self, *, profile=None):
        return tuple(
            replace(
                p,
                asset_pool_revision_id=self.pools[p.activation_channel].asset_pool_revision_id,
                release_fingerprint=self.pools[p.activation_channel].release_fingerprint,
            )
            for p in self.active
            if profile is None or p.profile == profile
        )

    def load_dataset(self, pool, *, role, **kwargs):
        if role == "implied_volatility":
            frame = resolve_dataset_revision(
                object_root=REFERENCE / "objects",
                manifest=self.manifest,
                start=kwargs.get("start"),
                end=kwargs.get("end"),
            )
            return frame
        return self.original.load_dataset(pool, role=role, **kwargs)

    def load_valuation_views(self, pool, **kwargs):
        return self.original.load_valuation_views(pool, **kwargs)


def main():
    runtime = json.loads((ROOT / "deployment/active-runtime.json").read_text(encoding="utf-8"))
    registry = FactorRegistry.model_validate_json(
        (ROOT / "v0.26/contracts/registries/factors.v0.26.0.json").read_text(encoding="utf-8")
    )
    assert registry.catalog is not None
    engine = create_engine(
        runtime["database_url"], connect_args={"options": "-c default_transaction_read_only=on"}
    )
    boundary = LocalReferenceBoundary(AssetPoolService(engine))
    data_root = Path(runtime["output_root"]) / "asset-data"
    contexts = RunContextService(boundary, project_root=ROOT, data_root=data_root)
    service = CatalogFactorDataService(
        boundary,
        contexts,
        FactorMaterializationService(LocalPublisher(), factor_root=OUT / "factors"),
        data_root=data_root,
        catalog=registry.catalog,
    )
    pool = boundary.pools["research_us_stock_sp500_historical"]
    chosen = tuple(
        sorted(
            {
                s.security_key
                for s in pool.asset_states
                if s.population_available
                and s.security_key.lower().split(":")[-1] in {"aapl", "msft", "amzn"}
            }
        )
    )
    if len(chosen) != 3:
        raise ValueError("catalog_smoke_requires_three_declared_assets")
    active_ids = {d.definition_id for d in load_factor_registry().definitions}
    ids = tuple(
        e.factor_id
        for e in registry.catalog.entries
        if e.visibility == "selectable" and e.formula_definition_id in active_ids
    )
    plan = service.resolve(
        ids,
        investment=InvestmentSelection(
            activation_channel=pool.activation_channel,
            selection=SubjectSelection(mode="subset", subject_keys=chosen),
        ),
        start=date(2026, 5, 4),
        end=date(2026, 6, 30),
    )
    print("Resolved", len(ids), "factors in", len(plan.groups), "groups", flush=True)
    results = []
    selected = []
    for group in plan.groups:
        from style_rotation.factor.data_access import FactorDataPlan

        print("Computing", group.context.activation_channel, len(group.entries), flush=True)
        selected.extend(service.materialize(FactorDataPlan((group,), plan.fingerprint)))
    for item in selected:
        rows = item.rows()
        detail = factor_catalog_detail(registry, item.entry.factor_id)
        native_pool = boundary.pools[item.materialization.context.activation_channel]
        bound_inputs = [native_pool.binding(role) for role in detail.dependency_roles]
        results.append(
            {
                "factor_id": item.entry.factor_id,
                "name_zh": item.entry.name.zh,
                "name_en": item.entry.name.en,
                "scope": item.entry.scope,
                "collection": item.entry.collection,
                "category": item.entry.category,
                "rows": len(rows),
                "valid": int(rows.value.notna().sum()),
                "missing": rows.missing_reason.value_counts().to_dict(),
                "first_valid_session": str(rows.loc[rows.value.notna(), "session_date"].min()),
                "observed_start": str(rows.session_date.min()),
                "observed_end": str(rows.session_date.max()),
                "bound_data_coverage_start": str(max(b.coverage_start for b in bound_inputs)),
                "bound_data_coverage_end": str(min(b.coverage_end for b in bound_inputs)),
                "input_history_start": str(item.materialization.context.window.input_history_start),
                "dependency_roles": detail.dependency_roles,
                "formula_review_status": "unit_mismatch_requires_decision"
                if item.entry.factor_id == "context.VIX_RV21_VARIANCE_GAP"
                else "reviewed",
                "input_history_sessions": detail.input_history_sessions,
                "full_history_required": detail.full_history_required,
                "native_pool": item.materialization.context.activation_channel,
                "factor_fingerprint": item.fingerprint,
                "validation_method": "active_release_materialization",
            }
        )
        print(item.entry.factor_id, results[-1]["valid"], "/", len(rows), flush=True)
    vix = next(r for r in selected if r.entry.factor_id == "context.VIX_LOG_LEVEL")
    raw = resolve_dataset_revision(
        object_root=REFERENCE / "objects", manifest=boundary.manifest
    ).set_index("session_date")
    rows = vix.rows().set_index("session_date")
    np.testing.assert_allclose(
        rows.value, np.log(raw.close_reference.reindex(rows.index)), atol=1e-12
    )
    assert (pd.to_datetime(rows.known_at, utc=True) >= raw.known_at.reindex(rows.index)).all()
    # Evaluate the new AST with explicit candidate metadata against the same verified
    # input bundle. This is not a candidate materialization or a data re-attestation.
    key = "context.vix_spy_annualized_variance_gap.w21"
    definition = next(d for d in registry.definitions if d.definition_id == key)
    bundle = contexts.load_required_inputs(vix.materialization.context)
    inputs = build_factor_runtime_inputs(
        bundle, registry=registry, definitions=(definition,), applicable_asset_types=None
    )
    actual = inputs.evaluator.evaluate_definitions((definition,)).outputs[key]
    spy = inputs.values["SPY.close_adj"]
    vix_values = inputs.values["vix.close_reference"]
    expected = (vix_values / 100).pow(2) - 252 * np.log(spy / spy.shift(1)).pow(2).rolling(
        21
    ).mean()
    np.testing.assert_allclose(actual, expected, atol=1e-12, equal_nan=True)
    dates = pd.DatetimeIndex(actual.index.get_level_values(-1))
    sample = actual.loc[(dates >= "2026-05-04") & (dates <= "2026-06-30")]
    assert len(sample) == 40 and sample.notna().all()
    detail = factor_catalog_detail(registry, key)
    receipt = next(r for r in results if r["factor_id"] == "context.VIX_LOG_LEVEL").copy()
    receipt.update(
        factor_id=key,
        name_zh=detail.entry.name.zh,
        name_en=detail.entry.name.en,
        rows=len(sample),
        valid=int(sample.notna().sum()),
        formula_review_status="reviewed",
        input_history_sessions=detail.input_history_sessions,
        dependency_roles=detail.dependency_roles,
        factor_fingerprint=detail.formula_fingerprint,
        validation_method="candidate_ast_on_verified_inputs_independent_numeric_oracle",
    )
    results.append(receipt)
    for entry in registry.catalog.entries:
        if entry.visibility == "selectable":
            for query in (entry.name.zh, entry.name.en, entry.factor_id):
                assert entry.factor_id in {
                    e.factor_id for e in search_catalog(registry.catalog, query)
                }
    details = [
        factor_catalog_detail(registry, e.factor_id).model_dump(mode="json")
        for e in registry.catalog.entries
    ]
    inventory = ROOT / "v0.26/inventory"
    (inventory / "s4-factor-details.json").write_text(
        json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (inventory / "s4-factor-coverage.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)
    report = {
        "status": "passed" if all(r["valid"] for r in results) else "coverage_gaps",
        "catalog_entries_tested": len(results),
        "fully_valid": sum(r["valid"] == r["rows"] for r in results),
        "some_valid": sum(r["valid"] > 0 for r in results),
        "formula_review_pending": [
            r["factor_id"] for r in results if r["formula_review_status"] != "reviewed"
        ],
        "validation_scope": (
            "2026-05-04 through 2026-06-30; asset factors on three named stocks; "
            "market factors on registered native universes; "
            "not a claim of full-history or all-asset availability"
        ),
        "investment_assets": chosen,
        "local_vix_revision": boundary.manifest.revision_fingerprint,
        "database_access": "read_only_transactions",
        "publication": "local_validation_only",
        "compute_release": "0.25.0",
        "candidate_formula_validation": (
            "explicit candidate AST; isolated candidate materialization "
            "covered separately by unit subprocess"
        ),
        "catalog_release": "0.26.0",
        "factors": results,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    engine.dispose()
    print(report["status"], report["some_valid"], "/", len(results), flush=True)


if __name__ == "__main__":
    main()
