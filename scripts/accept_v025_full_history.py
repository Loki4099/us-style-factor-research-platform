"""Recompute frozen CN parents from OHLCV in the isolated candidate database.

Frozen archives supply immutable configuration and comparison values only.
No archived factor, score, or target is fed into the candidate runtime.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pandas as pd
from accept_v025_p1_product import DATABASE, MANIFEST, OUTPUT, ROOT, SOURCE

FROZEN = Path("C:/Users/17866/QuantWork/CrosssectionalTimingResearch-runtime/cn")
REPORT = ROOT / "reports/v0.25/full-history"


def compare(actual, expected, keys, values):
    actual, expected = actual.copy(), expected.copy()
    for key in keys:
        actual[key] = actual[key].astype(str)
        expected[key] = expected[key].astype(str)
    merged = actual[keys + values].merge(
        expected[keys + values],
        on=keys,
        how="outer",
        suffixes=("_actual", "_frozen"),
        indicator=True,
        validate="one_to_one",
    )
    result = {
        "actual_rows": len(actual),
        "frozen_rows": len(expected),
        "unmatched_rows": int(merged._merge.ne("both").sum()),
        "values": {},
    }
    for key in values:
        a = pd.to_numeric(merged[key + "_actual"], errors="raise")
        b = pd.to_numeric(merged[key + "_frozen"], errors="raise")
        both = a.notna() & b.notna()
        result["values"][key] = {
            "missing_mismatch": int((a.isna() != b.isna()).sum()),
            "max_absolute_error": float((a[both] - b[both]).abs().max()) if both.any() else 0.0,
            "different_over_1e_10": int(((a - b).abs() > 1e-10).sum()),
        }
    return result


def overlays(production, runtime, factors, plan, parent, candidates, on_overlay=None):
    from style_rotation.experiment.runtime import ExperimentTimingBinding
    from style_rotation.factor.materialization import (
        FactorMaterializationRequest,
        load_factor_dataset,
    )
    from style_rotation.product.timing_inputs import (
        configuration_from_candidate,
        product_timing_stream_from_factors,
    )

    index = pd.read_csv(FROZEN / "overlay/v0_2/overlay_daily_nav_index_v0.2.csv")
    pool = production.asset_pools.resolve(
        profile="research_backtest", activation_channel="research_cn_etf_style9_plus_star1"
    )
    sid = next(s.security_sid for s in pool.asset_states if s.security_key == "cn:xshg:510300")
    start = min(
        s.effective_from
        for s in pool.asset_states
        if s.security_sid == sid and s.population_available and s.effective_from is not None
    )
    request = replace(
        plan.run_context_request,
        activation_channel=pool.activation_channel,
        asset_pool_revision_id=pool.asset_pool_revision_id,
        asset_selection_mode="subset",
        selected_security_sids=(sid,),
        window=replace(plan.run_context_request.window, input_history_start=start),
    )
    inputs = production.run_contexts.load_required_inputs(production.run_contexts.resolve(request))
    calendar = production.asset_pools.load_dataset(pool, role="calendar", data_root=SOURCE)
    calendar = calendar.loc[calendar.calendar_key.eq("XSHG")].copy()
    calendar["session_date"] = pd.to_datetime(calendar.session_date).dt.date
    cutoffs = {
        r.session_date: pd.Timestamp(r.close_at_utc).to_pydatetime()
        for r in calendar.itertuples()
        if start <= r.session_date <= request.window.result_end_session
    }
    output = {}
    for candidate in candidates:
        if candidate.parent != parent or candidate.timing is None:
            continue
        config = configuration_from_candidate(
            MANIFEST,
            candidate_key=candidate.product_key,
            product_version_id=uuid4(),
            anchor_security_sid=sid,
            history_start_session=start,
        )
        materialized = factors.materialize(
            inputs, FactorMaterializationRequest((config.factor_definition_id,), start)
        )
        stream = product_timing_stream_from_factors(config, materialized, decision_cutoffs=cutoffs)
        timed = replace(
            plan,
            timing_bindings=tuple(
                ExperimentTimingBinding(b.cell_request_id, config.method, stream)
                for b in plan.branches
            ),
        )
        timed = replace(timed, task_id=uuid5(NAMESPACE_URL, timed.fingerprint))
        result = runtime.run(timed)
        if result.branch_failures:
            output[candidate.product_key] = {"failures": str(result.branch_failures)}
            continue
        folder = REPORT / candidate.product_key
        folder.mkdir(parents=True, exist_ok=True)
        load_factor_dataset(materialized, "factor_value_daily").to_parquet(
            folder / "timing-factor.parquet", index=False
        )
        entry = {}
        for cell in result.cells:
            cost = 10 if cell.backtest.request.cost_profile_key.startswith("standard") else 20
            identity = candidate.source_strategy_key + f"::cost{cost}"
            row = index.loc[index.overlay_id.eq(identity)].iloc[0]
            path = Path(row.nav_path)
            assert hashlib.sha256(path.read_bytes()).hexdigest() == row.nav_sha256
            frozen = pd.read_parquet(path)
            actual = cell.backtest.daily_path
            actual.to_parquet(folder / f"daily-path-{cost}bps.parquet", index=False)
            cell.backtest.holdings.to_parquet(folder / f"holdings-{cost}bps.parquet", index=False)
            cell.backtest.trades.to_parquet(folder / f"trades-{cost}bps.parquet", index=False)
            entry[str(cost)] = {
                "actual_columns": list(actual.columns),
                "frozen_columns": list(frozen.columns),
                "frozen_path": str(path),
                "actual_rows": len(actual),
                "frozen_rows": len(frozen),
            }
        output[candidate.product_key] = entry
        if on_overlay is not None:
            on_overlay(candidate, result, materialized, sid)
        print("Completed overlay", candidate.product_key, flush=True)
    return output


def main(on_parent=None, on_overlay=None, signal_cache_directory=None):
    os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(MANIFEST)
    os.environ["STYLE_ROTATION_DATABASE_URL"] = DATABASE
    os.environ["STYLE_ROTATION_DATA_ROOT"] = str(SOURCE)
    os.environ["STYLE_ROTATION_FACTOR_CACHE_DIRECTORY"] = str(OUTPUT / "factor-cache")
    os.environ["STYLE_ROTATION_SIGNAL_CACHE_DIRECTORY"] = str(
        signal_cache_directory or OUTPUT / "signal-cache"
    )
    from style_rotation.api.app import _production_runtime
    from style_rotation.catalog.products import current_product_registry
    from style_rotation.experiment.compilation import (
        DraftAssetSelection,
        DraftModelSelection,
        DraftSignalSelection,
        DraftStrategySelection,
        ExperimentDraftSelection,
    )
    from style_rotation.experiment.run_context import ResolvedRunWindow
    from style_rotation.experiment.runtime import ExperimentRuntime
    from style_rotation.factor.materialization import (
        FactorMaterializationService,
        load_factor_dataset,
    )
    from style_rotation.persistence.session import create_postgres_engine
    from style_rotation.signal.views import CrossSectionalRankStep

    REPORT.mkdir(parents=True, exist_ok=True)
    production = _production_runtime(create_postgres_engine(DATABASE), project_root=ROOT)
    # Deliberately cold-compute: the snapshot contains historical SQL cache
    # references whose physical files were not copied to the isolated instance.
    factors = FactorMaterializationService(
        production.factors._repository, factor_root=OUTPUT / "full-history-factor-cache"
    )
    runtime = ExperimentRuntime(
        run_contexts=production.run_contexts, factors=factors, signals=production.signals
    )
    parents = {}
    for candidate in current_product_registry().deployment_candidates:
        parent = candidate.parent
        lane = "style_weekly" if parent.frequency == "weekly" else "industry_monthly"
        label = "ridge" if parent.training_preset_key else f"ew{len(parent.factor_definition_ids)}"
        parents.setdefault((lane, label, parent.top_k), parent)
    report = {}
    overlay_report = {}
    for (lane, label, top_k), parent in parents.items():
        key = f"{lane}-{label}-k{top_k}"
        print("Recomputing", key, flush=True)
        folder = FROZEN / "factor-combinations-v1" / lane
        summary = json.loads(next(folder.glob("*summary.json")).read_text(encoding="utf-8"))
        archive_path = next(folder.glob("*evidence.zip"))
        assert hashlib.sha256(archive_path.read_bytes()).hexdigest() == summary["archive_sha256"]
        with zipfile.ZipFile(archive_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            window = ResolvedRunWindow(
                **{k: date.fromisoformat(v) for k, v in summary["window"]["window"].items()}
            )
            signals = tuple(
                DraftSignalSelection(f"f{i}", factor, (CrossSectionalRankStep(),))
                for i, factor in enumerate(parent.factor_definition_ids)
            )
            assert parent.factor_transform == "cs_rank_centered"
            assert parent.asset_selection_mode == "all_pool"
            draft = ExperimentDraftSelection(
                activation_channel=manifest["run_context"]["activation_channel"],
                asset_selection=DraftAssetSelection("all_pool"),
                signals=signals,
                models=(
                    DraftModelSelection(
                        label,
                        parent.model_family_key,
                        tuple(s.selection_key for s in signals),
                        parent.target_key,
                        parent.training_preset_key,
                    ),
                ),
                strategies=(
                    DraftStrategySelection(
                        key,
                        label,
                        "cross_section_rank_top_k_etf",
                        f"k{top_k}",
                        (parent.frequency,),
                        "formal",
                    ),
                ),
            )
            # Use the compiler's normal definitions and branch construction with the
            # exact archived shared-batch warmup, not a newly optimized window.
            resolved = production.compiler._resolve_draft(draft)
            actual_keys = {s.security_key for s in resolved.pool.asset_states}
            assert actual_keys == set(parent.security_allowlist), "frozen_allowlist_changed"
            assert (
                str(resolved.pool.asset_pool_revision_id)
                == manifest["run_context"]["asset_pool_revision_id"]
            )
            choices = production.compiler._window_choices(resolved)
            choice = replace(choices[0], window=window)
            plan = production.compiler._build_plan(draft, resolved=resolved, choice=choice)
            plan = replace(plan, task_id=uuid5(NAMESPACE_URL, plan.fingerprint))
            result = runtime.run(
                plan,
                on_progress=lambda e, key=key: (
                    print(key, e.stage_key, e.status, flush=True)
                    if e.completed_units == e.total_units
                    else None
                ),
            )
            if result.branch_failures:
                report[key] = {"failures": str(result.branch_failures)}
                (REPORT / "parent-parity.json").write_text(
                    json.dumps(report, indent=2), encoding="utf-8"
                )
                continue
            actual_factors = load_factor_dataset(result.factors, "factor_value_daily")
            frozen_factors = pd.read_parquet(
                io.BytesIO(archive.read("factors/factor_value_daily.parquet"))
            )
            frozen_factors = frozen_factors.loc[
                frozen_factors.factor_definition_id.isin(parent.factor_definition_ids)
            ]
            entry = {
                "window": summary["window"]["window"],
                "factor_parity": compare(
                    actual_factors,
                    frozen_factors,
                    ["session_date", "security_sid", "factor_definition_id"],
                    ["value"],
                ),
                "costs": {},
            }
            parent_folder = REPORT / key
            parent_folder.mkdir(parents=True, exist_ok=True)
            actual_factors.to_parquet(parent_folder / "factors.parquet", index=False)
            model = result.models[0]
            frozen_branch = next(b for b in summary["branches"] if b["model_label"] == label)
            frozen_model = next(
                m
                for m in manifest["models"]
                if m["model_member_id"] == frozen_branch["model_member_id"]
            )
            scores = pd.read_parquet(io.BytesIO(archive.read(frozen_model["score_archive_member"])))
            entry["score_parity"] = compare(
                model.scores, scores, ["session_date", "security_sid"], ["score"]
            )
            from style_rotation.api.experiment_evidence import experiment_evidence_archive
            from style_rotation.experiment.runtime import ExperimentTaskSnapshot

            now = datetime.now(UTC)
            payload, _ = experiment_evidence_archive(
                ExperimentTaskSnapshot(
                    result.task_id,
                    result.plan_fingerprint,
                    "completed",
                    now,
                    now,
                    (),
                    result=result,
                )
            )
            (parent_folder / "evidence.zip").write_bytes(payload)
            entry["release_sha256"] = result.context.contract_release_sha256
            entry["archive_sha256"] = hashlib.sha256(payload).hexdigest()
            for cell in result.cells:
                cost = cell.backtest.request.cost_profile_key
                old = next(
                    b
                    for b in summary["branches"]
                    if b["model_label"] == label
                    and b["strategy_preset_key"] == f"k{top_k}"
                    and b["cost_profile_key"] == cost
                )
                branch = next(
                    b
                    for b in manifest["branches"]
                    if b["experiment_run_id"] == old["experiment_run_id"]
                )
                frozen_targets = pd.read_parquet(
                    io.BytesIO(archive.read(branch["archive_members"]["strategy_targets"]))
                )
                frozen_path = pd.read_parquet(
                    io.BytesIO(archive.read(branch["archive_members"]["daily_path"]))
                )
                output = REPORT / key / cost
                output.mkdir(parents=True, exist_ok=True)
                cell.strategy.targets.to_parquet(output / "targets.parquet", index=False)
                cell.backtest.daily_path.to_parquet(output / "daily-path.parquet", index=False)
                cell.backtest.holdings.to_parquet(output / "holdings.parquet", index=False)
                cell.backtest.trades.to_parquet(output / "trades.parquet", index=False)
                entry["costs"][cost] = {
                    "targets": compare(
                        cell.strategy.targets,
                        frozen_targets,
                        ["decision_session", "security_sid"],
                        ["target_weight"],
                    ),
                    "path": compare(
                        cell.backtest.daily_path,
                        frozen_path,
                        ["session_date"],
                        [
                            "net_nav",
                            "gross_nav",
                            "one_way_turnover",
                            "transaction_cost_fraction",
                            "reserve_weight",
                        ],
                    ),
                    "path_columns": list(cell.backtest.daily_path.columns),
                    "frozen_path_columns": list(frozen_path.columns),
                }
            report[key] = entry
            (REPORT / "parent-parity.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            print(key, json.dumps(entry), flush=True)
            if on_parent is not None:
                on_parent(parent, result)
            overlay_report.update(
                overlays(
                    production,
                    runtime,
                    factors,
                    plan,
                    parent,
                    current_product_registry().deployment_candidates,
                    on_overlay=on_overlay,
                )
            )
            (REPORT / "overlay-parity.json").write_text(
                json.dumps(overlay_report, indent=2), encoding="utf-8"
            )


if __name__ == "__main__":
    main()
