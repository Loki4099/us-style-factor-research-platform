"""Read-only downstream replay of archived real scores; never product acceptance."""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path
from typing import get_type_hints
from uuid import uuid4

import pandas as pd
from pydantic import TypeAdapter
from sqlalchemy import create_engine

from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    run_investment_target_plan,
)
from style_rotation.experiment.run_context import ResolvedRunContext, RunContextService
from style_rotation.strategy.framework_runtime import build_framework_targets

ROOT = Path(__file__).resolve().parents[1]


def context_from_archive(document):
    raw = dict(document)
    raw.pop("schema")
    raw["window"] = raw.pop("resolved_window")
    raw["head_generation_at_resolution"] = None
    hints = get_type_hints(ResolvedRunContext)
    values = {k: TypeAdapter(hints[k]).validate_python(v) for k, v in raw.items()}
    identity = {
        k: v for k, v in values.items() if k not in ("window", "head_generation_at_resolution")
    }
    for key in ("security_asset_states", "dataset_bindings", "lifecycle_events"):
        identity[key] = tuple(v.identity_document() for v in values[key])
    identity.update(schema=document["schema"], resolved_window=values["window"].identity_document())
    return ResolvedRunContext(**values, run_context_id=sha256_hexdigest(identity))


def compare(left, right, keys, values, *, strict=True):
    a, b = left[keys + values].copy(), right[keys + values].copy()
    for key in keys:
        a[key], b[key] = a[key].astype(str), b[key].astype(str)
    joined = a.merge(
        b, on=keys, how="outer", suffixes=("_new", "_old"), indicator=True, validate="one_to_one"
    )
    result = {
        "rows_new": len(a),
        "rows_old": len(b),
        "unmatched": int(joined._merge.ne("both").sum()),
    }
    for value in values:
        delta = (joined[value + "_new"] - joined[value + "_old"]).abs()
        result[value] = float(delta.max()) if len(delta) else 0.0
        result[value + "_different_rows"] = int((delta > 1e-10).sum())
        if strict:
            assert not (joined[value + "_new"].isna() != joined[value + "_old"].isna()).any()
            assert not (delta > 1e-10).any(), (value, result)
    if strict:
        assert result["unmatched"] == 0, result
    return result


def main():
    os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(
        ROOT / "v0.25/contract_release.v0.25.0.json"
    )
    engine = create_engine(
        "postgresql+psycopg://style_rotation:style_rotation@127.0.0.1:55525/style_rotation_v025_p1"
    )
    service = RunContextService.from_asset_pool_service(
        AssetPoolService(engine), project_root=ROOT, data_root=ROOT / "data/v025-p1/asset-data"
    )
    report = {
        "scope": "fixed archived real model scores; downstream only; no frontend acceptance",
        "results": {},
    }
    for folder in sorted((ROOT / "data/v025-p1/deployment-replay").iterdir()):
        archive_path = folder / "evidence.zip"
        if not archive_path.is_file():
            continue
        print("replay", folder.name, flush=True)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                context = context_from_archive(manifest["run_context"])
                inputs = service.load_required_inputs(context)
                model = manifest["models"][0]
                scores = pd.read_parquet(io.BytesIO(archive.read(model["score_archive_member"])))
                scores["decision_id"] = pd.to_datetime(scores.session_date).dt.date
                # Legacy score parquet stores UTC without timezone; the old loader
                # normalizes it with utc=True before enforcing decision cutoffs.
                scores["known_at"] = pd.to_datetime(scores.known_at, utc=True)
                missing_score_rows = int(scores.score.isna().sum())
                # A missing score is not a signal. Keep new decision-day coverage
                # validation intact; any missing eligible decision score still fails.
                scores["factor_history_ready"] = ~scores.missing_reason.eq("insufficient_history")
                scores = scores.loc[scores.score.notna() | ~scores.factor_history_ready].copy()
                factor_member = next(
                    n for n in archive.namelist() if n.endswith("factor_value_daily.parquet")
                )
                factors = pd.read_parquet(io.BytesIO(archive.read(factor_member)))
                ids = sorted(factors.factor_definition_id.unique())
                branch = manifest["branches"][0]
                top_k = int(branch["strategy_id"].split(":k")[1].split(":")[0])
                chain = {
                    "sources": [
                        {
                            "source_key": "investment",
                            "source_kind": "ohlcv",
                            "activation_channel": context.activation_channel,
                            "dataset_role": "valuation_market",
                            "selection": {"mode": "all_pool", "subject_keys": []},
                        }
                    ],
                    "factors": [
                        {
                            "signal_key": f"signal_{i}",
                            "source_key": "investment",
                            "definition_id": str(fid),
                            "transforms": [],
                        }
                        for i, fid in enumerate(ids)
                    ],
                    "model": {
                        "family_key": model["request"]["family_key"],
                        "ordered_signal_keys": [f"signal_{i}" for i in range(len(ids))],
                        "parameter_preset_key": None,
                        "training_preset_key": None,
                        "target_key": None,
                    },
                    "output": {"method": "same_security_identity", "axis": "investment_security"},
                }
                # This selection invokes target construction only. Archived model scores
                # are fixed, so the source/factor/model chain is not rerun or validated here.
                selection = FrameworkExperimentSelection.model_validate(
                    {
                        "schema_version": "v0.25.framework_experiment.v1",
                        "investment": {
                            "activation_channel": context.activation_channel,
                            "selection": {"mode": "all_pool", "subject_keys": []},
                        },
                        "branches": [
                            {
                                "framework": "cross_sectional",
                                "top_k": top_k,
                                "allocation": "equal_weight_selected",
                                "frequencies": [branch["schedule_key"]],
                                "signals": chain,
                            }
                        ],
                        "execution": {
                            "composition": "latest_base_target_times_exposure",
                            "independent_timing_base": (
                                "equal_weight_eligible_investments_at_decision"
                            ),
                            "simultaneous_update": "apply_both_then_net_once",
                            "execution": "next_legal_investment_session_open",
                            "cash": "zero_return_no_leverage",
                        },
                    }
                )
                plan = build_framework_targets(
                    selection,
                    inputs,
                    {"cross_sectional": scores},
                    input_fingerprint=model["score_fingerprint"],
                )[0].plan
                entry = {
                    "context_id": context.run_context_id,
                    "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                    "score_fingerprint": model["score_fingerprint"],
                    "environment": context.market_execution_environment_key,
                    "missing_score_rows": missing_score_rows,
                    "costs": {},
                }
                for old in manifest["branches"]:
                    result = run_investment_target_plan(
                        inputs, plan, BacktestRunRequest(uuid4(), old["cost_profile_key"])
                    )

                    def read(name, members=old["archive_members"], source=archive):
                        return pd.read_parquet(io.BytesIO(source.read(members[name])))

                    old_targets = read("strategy_targets")
                    old_targets = old_targets.loc[old_targets.selected_at_decision]
                    new_targets = pd.DataFrame(
                        [
                            {
                                "decision_session": d.decision_session,
                                "security_sid": sid,
                                "target_weight": float(weight),
                            }
                            for d in plan.decisions
                            for sid, weight in d.target.asset_weights
                        ]
                    )
                    target_comparison = compare(
                        new_targets,
                        old_targets,
                        ["decision_session", "security_sid"],
                        ["target_weight"],
                    )
                    old_path = read("daily_path")
                    paired = result.daily_path.set_index("session_date").join(
                        old_path.set_index("session_date"), lsuffix="_new", rsuffix="_old"
                    )
                    changed = (paired.gross_nav_new - paired.gross_nav_old).abs() > 1e-10
                    first_change = None
                    if changed.any():
                        date = paired.index[changed][0]
                        row = paired.loc[date]
                        reason = str(row.execution_constraint_reason_old)
                        assert "frozen_holding_occupies_strategy_slot" in reason, (date, reason)
                        first_change = {
                            "session": str(date),
                            "old_reason": reason,
                            "new_reason": str(row.execution_constraint_reason_new),
                        }
                    entry["costs"][old["cost_profile_key"]] = {
                        "targets": target_comparison,
                        "first_execution_difference": first_change,
                        "daily": compare(
                            result.daily_path,
                            old_path,
                            ["session_date"],
                            ["gross_nav", "net_nav", "benchmark_nav", "transaction_cost_fraction"],
                            strict=False,
                        ),
                        "trades": compare(
                            result.trades,
                            read("trades"),
                            ["execution_session", "security_sid", "side"],
                            ["execution_price", "signed_weight_change"],
                            strict=False,
                        ),
                        "holdings": compare(
                            result.holdings,
                            read("holdings"),
                            ["session_date", "security_sid"],
                            ["close_weight"],
                            strict=False,
                        ),
                    }
                report["results"][folder.name] = {
                    "status": (
                        "targets_match_execution_differs_at_authorized_frozen_event"
                        if any(c["first_execution_difference"] for c in entry["costs"].values())
                        else "matched_within_1e_10"
                    ),
                    **entry,
                }
        except Exception as error:
            report["results"][folder.name] = {"status": "failed", "reason": str(error)}
            print(type(error).__name__, str(error)[:300], flush=True)
    output = ROOT / "reports/v0.25/downstream-execution-parity.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print({key: item["status"] for key, item in report["results"].items()}, flush=True)
    if any(item["status"] == "failed" for item in report["results"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
