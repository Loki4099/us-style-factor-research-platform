"""Read frozen research values in place and audit native daily-state parity."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from style_rotation.catalog.research_contract_types import (
    ExpandingPercentileTimingRuleSeed,
    MarketTimingInputBindingSeed,
)
from style_rotation.strategy.market_timing import (
    ExpandingPercentileStateMachine,
    TimingObservation,
)

# Research IDs are evidence lookup keys, never runtime compatibility aliases.
EVIDENCE_FACTORS = {
    "TFS01_RAW_MARKET_RV126": "core.realized_volatility.w126",
    "TFS02_RAW_MARKET_NATR20": "core.normalized_atr.w20",
    "TFS04_RAW_MARKET_AMIHUD20": "core.amihud_illiquidity.w20",
}


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--factor-values", type=Path, required=True)
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    freeze = pd.read_csv(args.freeze)
    selected = freeze.loc[freeze.selection_id.isin(EVIDENCE_FACTORS)]
    if len(selected) != 6 or selected.duplicated(["selection_id", "pool"]).any():
        raise ValueError("Expected exactly three frozen raw factors in each of two pools")
    raw_hash = file_hash(args.factor_values)
    if set(selected.raw_market_values_sha256) != {raw_hash}:
        raise ValueError("Raw factor artifact differs from the frozen source hash")
    values = pd.read_parquet(args.factor_values)
    rule = ExpandingPercentileTimingRuleSeed(
        rule_type="expanding_percentile_hysteresis",
        minimum_reference_observations=252,
        entry_percentile="0.800000000000000000",
        exit_percentile="0.600000000000000000",
        risk_map=1,
        percentile_tie_policy="historical_less_than_or_equal",
        reference_policy="finite_observations_strictly_before_current",
        first_ready_policy="neutral",
        pre_ready_state="neutral",
        post_ready_missing_state="carry_last_valid",
        observation_frequency="daily",
        activation="next_session",
    )
    rows = []
    for frozen in selected.itertuples(index=False):
        part = values.loc[
            values.pool.eq(frozen.pool) & values.factor_id.eq(frozen.node_id)
        ].sort_values("session_date")
        binding = MarketTimingInputBindingSeed(
            scope="MARKET",
            factor_definition_id=EVIDENCE_FACTORS[frozen.selection_id],
            anchor_security="cn:xshg:510300",
            factor_series_revision_id=raw_hash,
        )
        machine = ExpandingPercentileStateMachine(binding, rule)
        raw_states: list[float] = []
        first_ready = None
        operational: list[str] = []
        for record in part.itertuples(index=False):
            session = pd.Timestamp(record.session_date).date()
            cutoff = datetime.combine(session, time(15), ZoneInfo("Asia/Shanghai"))
            event = machine.observe(
                TimingObservation(
                    session_date=session,
                    known_at=cutoff,
                    decision_cutoff=cutoff,
                    raw_value=None if pd.isna(record.raw_value) else float(record.raw_value),
                )
            )
            operational.append(event.state_after)
            raw_states.append(
                (1.0 if event.state_after == "neutral" else 0.0)
                if event.valid_state_observation
                else -1.0
            )
            if event.valid_state_observation and first_ready is None:
                first_ready = {
                    "session": str(session),
                    "percentile": event.percentile,
                    "would_enter_without_initial_neutral": event.percentile >= 0.8,
                }
        # This exact serializer belongs to the research evidence hash, not runtime identity.
        evidence_frame = pd.DataFrame(
            {
                "session_date": pd.to_datetime(part.session_date).dt.normalize().to_numpy(),
                "sid": "POOL_DATE_UNIT",
                "state": raw_states,
            }
        )
        actual = hashlib.sha256(
            json.dumps(
                evidence_frame.astype(str).values.tolist(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        rows.append(
            {
                "selection_id": frozen.selection_id,
                "factor_definition_id": binding.factor_definition_id,
                "pool": frozen.pool,
                "rows": len(part),
                "expected_hash": frozen.state_hash,
                "actual_hash": actual,
                "passed": actual == frozen.state_hash,
                "first_ready": first_ready,
                "operational_state_hash": hashlib.sha256(
                    json.dumps(operational, separators=(",", ":")).encode("utf-8")
                ).hexdigest(),
            }
        )
    passed = all(row["passed"] for row in rows)
    for selection in EVIDENCE_FACTORS:
        pair = [row for row in rows if row["selection_id"] == selection]
        passed = passed and len({row["operational_state_hash"] for row in pair}) == 1
    report = {
        "status": "passed" if passed else "failed",
        "scope": "state replay from frozen raw values; not factor or economic-result parity",
        "raw_values_sha256": raw_hash,
        "freeze_sha256": file_hash(args.freeze),
        "first_ready_policy": "neutral",
        "research_missing_hash_value": -1.0,
        "operational_missing_policy": "neutral before ready; carry last state after ready",
        "checks": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
