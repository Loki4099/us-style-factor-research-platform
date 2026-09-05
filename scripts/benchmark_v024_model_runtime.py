from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import tempfile
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from time import perf_counter

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import numpy as np
import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolDatasetBinding,
    AssetPoolEligibility,
    ResolvedAssetPool,
)
from style_rotation.experiment.run_context import (
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
)
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.model.runtime import ModelRunRequest, ModelRuntime
from style_rotation.signal.materialization import SignalMaterializationService
from style_rotation.signal.views import (
    CrossSectionalRankStep,
    SignalViewCompileRequest,
    compile_signal_view,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp3-model-runtime.v0.24.json"
FACTOR_IDS = (
    "core.total_return.w5",
    "core.total_return.w20",
    "core.total_return.w60",
    "core.total_return.w120",
    "core.lagged_return.l120_s20",
    "core.moving_average_ratio.s20_l60",
    "core.moving_average_ratio.s60_l120",
    "core.rsi.w14",
)


class _Boundary:
    def __init__(self, pool: ResolvedAssetPool) -> None:
        self.pool = pool

    def resolve(self, **_kwargs: object) -> ResolvedAssetPool:
        return self.pool

    def load_dataset(self, *_args: object, **_kwargs: object) -> pd.DataFrame:
        raise AssertionError("benchmark constructs the already-resolved input bundle")


class _Publisher:
    def publish_dataset_revision(
        self,
        manifest: object,
        *,
        knowledge_cutoff_at: object,
        inputs: object,
    ) -> uuid.UUID:
        del knowledge_cutoff_at, inputs
        return uuid.uuid5(uuid.NAMESPACE_URL, f"benchmark-factor:{manifest.revision_fingerprint}")


def _pool(
    *, assets: int, coverage_start: date, coverage_end: date, etf_count: int = 0
) -> ResolvedAssetPool:
    if etf_count < 0 or etf_count > assets:
        raise ValueError("benchmark ETF count escaped the asset population")
    securities = tuple(
        uuid.uuid5(uuid.NAMESPACE_URL, f"model-benchmark-security:{ordinal}")
        for ordinal in range(assets)
    )
    roles = ("benchmark_market", "calendar", "valuation_market")
    bindings = tuple(
        AssetPoolDatasetBinding(
            dataset_role=role,
            data_category=(
                "trading_calendar_session" if role == "calendar" else "daily_ohlcv_market_bar"
            ),
            dataset_key="calendar_session" if role == "calendar" else "market_daily_bar",
            dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, f"model-benchmark-dataset:{role}"),
            revision_fingerprint=sha256_hexdigest({"benchmark_role": role}),
            quality_assessment_id=uuid.uuid5(uuid.NAMESPACE_URL, f"model-benchmark-quality:{role}"),
            coverage_start=coverage_start,
            coverage_end=coverage_end,
        )
        for role in roles
    )
    eligibility = tuple(
        AssetPoolEligibility(
            security_sid=security_sid,
            listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, f"model-benchmark-listing:{security_sid}"),
            security_key=f"benchmark-security-{ordinal:04d}",
            name=f"Benchmark Security {ordinal}",
            asset_class="equity",
            instrument_type=(
                "ETF" if ordinal >= assets - etf_count else "common_stock"
            ),
            venue_mic="XNYS",
            currency="USD",
            calendar_key="XNYS",
            effective_from=coverage_start,
            effective_to=None,
            observed_at=None,
            eligible=True,
            reason_codes=(),
        )
        for ordinal, security_sid in enumerate(securities)
    )
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-benchmark-pool"),
        profile="research_backtest",
        activation_channel="research_model_benchmark",
        head_generation=1,
        universe_definition_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-benchmark-universe"),
        universe_key="model_benchmark",
        membership_mode="reconstructed",
        membership_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-benchmark-membership"),
        data_binding_set_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-benchmark-bindings"),
        quality_gate_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-benchmark-gate"),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        release_fingerprint=sha256_hexdigest(
            {"fixture": "model-benchmark", "assets": assets, "etfs": etf_count}
        ),
        bindings=bindings,
        eligibility=eligibility,
    )


def _inputs(
    *, session_count: int, asset_count: int, etf_count: int = 0
) -> ResolvedRunInputs:
    sessions = pd.bdate_range("2010-01-04", periods=session_count)
    first_factor_ready = 120
    first_prediction = max(300, first_factor_ready + 160)
    if first_prediction + 3 >= session_count:
        raise ValueError("benchmark requires enough sessions after the first prediction")
    pool = _pool(
        assets=asset_count,
        coverage_start=sessions[0].date(),
        coverage_end=sessions[-1].date(),
        etf_count=etf_count,
    )
    window = ResolvedRunWindow(
        requested_start=sessions[first_prediction].date(),
        requested_end=sessions[-1].date(),
        input_history_start=sessions[0].date(),
        first_factor_ready_session=sessions[first_factor_ready].date(),
        first_model_prediction_session=sessions[first_prediction].date(),
        first_decision_session=sessions[first_prediction + 1].date(),
        first_execution_session=sessions[first_prediction + 2].date(),
        last_valid_decision_session=sessions[-2].date(),
        last_valid_execution_session=sessions[-1].date(),
        result_end_session=sessions[-1].date(),
    )
    context = RunContextService(
        _Boundary(pool), project_root=ROOT, data_root=ROOT / "data"
    ).resolve(
        RunContextRequest(
            profile="research_backtest",
            activation_channel="research_model_benchmark",
            window=window,
            factor_dataset_ids=(),
        )
    )
    ordinal = np.arange(session_count, dtype=np.float64)
    source_as_of = datetime(2026, 9, 3, tzinfo=UTC)
    panels: list[pd.DataFrame] = []
    for asset_ordinal, security_sid in enumerate(context.eligible_security_sids):
        trend = 50.0 + asset_ordinal * 0.4 + ordinal * (0.02 + asset_ordinal * 0.00001)
        cycle = np.sin(ordinal / (8.0 + asset_ordinal % 17)) * (
            1.0 + asset_ordinal / max(asset_count, 1)
        )
        close = trend + cycle
        panels.append(
            pd.DataFrame(
                {
                    "security_sid": str(security_sid),
                    "session_date": sessions,
                    "open_adj": close * (0.998 + (asset_ordinal % 5) * 0.0001),
                    "high_adj": close * 1.01,
                    "low_adj": close * 0.99,
                    "close_adj": close,
                    "adjustment_factor": 1.0,
                    "volume_provider_split_normalized": (
                        1_000_000.0 + ordinal * 50.0 + asset_ordinal * 1_000.0
                    ),
                    "source_as_of_at": source_as_of,
                }
            )
        )
    market = pd.concat(panels, ignore_index=True)
    benchmark = market.loc[market["security_sid"] == str(context.eligible_security_sids[0])].copy()
    return ResolvedRunInputs(
        context=context,
        frames={
            "benchmark_market": benchmark,
            "calendar": pd.DataFrame(
                {
                    "calendar_key": "XNYS",
                    "session_date": sessions,
                    "close_at_utc": pd.to_datetime(sessions).tz_localize("UTC")
                    + pd.Timedelta(hours=21),
                }
            ),
            "valuation_market": market,
        },
    )


def _benchmark(*, sessions: int, assets: int) -> dict[str, object]:
    inputs = _inputs(session_count=sessions, asset_count=assets)
    with tempfile.TemporaryDirectory(prefix="migratorybird-wp3-model-") as directory:
        temporary = Path(directory)
        factor_started = perf_counter()
        factors = FactorMaterializationService(
            _Publisher(), factor_root=temporary / "factors"
        ).materialize(
            inputs,
            FactorMaterializationRequest(definition_ids=FACTOR_IDS),
        )
        factor_seconds = perf_counter() - factor_started
        views = tuple(
            compile_signal_view(
                SignalViewCompileRequest(
                    definition_id=definition_id,
                    asset_type="stock",
                    asset_context_fingerprint=(inputs.context.asset_pool_release_fingerprint),
                    transforms=(CrossSectionalRankStep(),),
                )
            )
            for definition_id in FACTOR_IDS
        )
        signal_started = perf_counter()
        signals = SignalMaterializationService(cache_root=temporary / "signals").materialize(
            factors, signal_views=views
        )
        signal_seconds = perf_counter() - signal_started
        signal_ids = tuple(item.signal_view_id for item in views)
        registry = current_research_method_registry()
        requests = [
            ModelRunRequest(
                model_member_id=f"{preset.model_key}.{preset.preset_key}.benchmark",
                family_key=preset.model_key,
                ordered_signal_definition_ids=signal_ids,
                target_key="forward_rank_h5",
                training_preset_key=preset.preset_key,
            )
            for preset in registry.training_presets
        ]
        requests.extend(
            (
                ModelRunRequest(
                    "single_signal_identity.benchmark",
                    "single_signal_identity",
                    (signal_ids[0],),
                ),
                ModelRunRequest(
                    "flat_equal_weight_mean.benchmark",
                    "flat_equal_weight_mean",
                    signal_ids,
                ),
                ModelRunRequest(
                    "hierarchical_weighted_mean.benchmark",
                    "hierarchical_weighted_mean",
                    signal_ids,
                    dimension_keys=(
                        "momentum",
                        "momentum",
                        "momentum",
                        "momentum",
                        "reversal",
                        "trend",
                        "trend",
                        "oscillator",
                    ),
                ),
            )
        )
        runtime = ModelRuntime()
        results: list[dict[str, object]] = []
        checksums: list[str] = []
        for request in requests:
            started = perf_counter()
            result = runtime.run(inputs, signals, request)
            cold_seconds = perf_counter() - started
            reuse_started = perf_counter()
            reused = runtime.run(inputs, signals, request)
            reuse_seconds = perf_counter() - reuse_started
            if not reused.reused or reused.score_fingerprint != result.score_fingerprint:
                raise RuntimeError("exact Model result was not reused")
            checksums.append(result.score_fingerprint)
            results.append(
                {
                    "model_member_id": request.model_member_id,
                    "family_key": request.family_key,
                    "training_preset_key": request.training_preset_key,
                    "cold_wall_seconds": cold_seconds,
                    "exact_reuse_wall_seconds": reuse_seconds,
                    "score_row_count": len(result.scores),
                    "model_state_count": len(result.fitted_states),
                    "stats": asdict(result.stats),
                }
            )
        return {
            "factor_seconds": factor_seconds,
            "factor_rows": sum(item.row_count for item in factors.datasets),
            "signal_seconds": signal_seconds,
            "signal_rows": signals.row_count,
            "model_results": results,
            "result_checksum": hashlib.sha256("".join(checksums).encode()).hexdigest(),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark every frozen v0.24 Model preset on one shared daily panel"
    )
    parser.add_argument("--sessions", type=int, default=504)
    parser.add_argument("--assets", type=int, default=40)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    if args.sessions < 304 or args.assets < 2:
        parser.error("sessions >= 304 and assets >= 2 are required")

    benchmark = _benchmark(sessions=args.sessions, assets=args.assets)
    document = {
        "schema": "migratory_bird.wp3_model_runtime_benchmark.v1",
        "release_key": "MigratoryBird-v0.24",
        "recorded_at": datetime.now(UTC).isoformat(),
        "scope": {
            "work_package": "WP3.3",
            "purpose": "exercise every frozen Model preset through one Signal-to-Model runtime",
            "non_authority": "observational performance evidence, not a business contract",
            "schedule_semantics": (
                "daily score is built once; weekly/monthly are downstream consumers and absent here"
            ),
        },
        "environment": {
            "python": sys.version,
            "platform": platform.platform(),
            "numpy": np.__version__,
            "thread_environment": {
                key: os.environ.get(key)
                for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
            },
        },
        "fixture": {
            "sessions": args.sessions,
            "assets": args.assets,
            "features": len(FACTOR_IDS),
            "panel_rows": args.sessions * args.assets,
            "factor_definition_ids": FACTOR_IDS,
            "target": "forward_rank_h5",
            "fold_policy": "daily_expanding_126_21_21_v1",
        },
        "result": benchmark,
    }
    encoded = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(encoded, encoding="utf-8")
    print(f"wrote {output.relative_to(ROOT)} sha256={hashlib.sha256(encoded.encode()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
