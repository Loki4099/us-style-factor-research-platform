"""Causal projection of a native signal onto investment decision cutoffs."""

from __future__ import annotations

from datetime import timedelta

import pandas as pd


class SignalAlignmentError(ValueError):
    pass


def align_signal_to_decisions(
    rows: pd.DataFrame,
    decisions: pd.DataFrame,
    *,
    subject_sids: tuple[str, ...],
    maximum_age: timedelta,
) -> pd.DataFrame:
    """Keep missing observations and provenance; never join by calendar date alone.

    Call per signal definition. ``known_at`` comes from the verified materialized
    signal, not the file download timestamp. The caller must declare staleness.
    """
    required = {"security_sid", "session_date", "known_at", "value", "missing_reason"}
    if not required <= set(rows) or not {"decision_id", "cutoff_at"} <= set(decisions):
        raise SignalAlignmentError("alignment_columns_missing")
    if not subject_sids or len(set(subject_sids)) != len(subject_sids):
        raise SignalAlignmentError("alignment_subjects_invalid")
    if maximum_age <= timedelta(0):
        raise SignalAlignmentError("alignment_staleness_must_be_positive")
    if decisions["decision_id"].duplicated().any():
        raise SignalAlignmentError("alignment_decision_ids_duplicated")
    if "signal_definition_id" in rows and rows["signal_definition_id"].nunique() > 1:
        raise SignalAlignmentError("align_one_signal_at_a_time")
    for frame, column in ((rows, "known_at"), (decisions, "cutoff_at")):
        if any(pd.isna(v) or pd.Timestamp(v).tzinfo is None for v in frame[column]):
            raise SignalAlignmentError("alignment_timestamps_must_be_aware_and_present")
    source = rows.copy(deep=True)
    source["security_sid"] = source["security_sid"].astype(str)
    source["known_at"] = pd.to_datetime(source["known_at"], utc=True)
    source["session_date"] = pd.to_datetime(source["session_date"])
    if source.duplicated(["security_sid", "session_date"]).any():
        raise SignalAlignmentError("alignment_requires_one_pinned_observation_per_session")
    cutoffs = decisions[["decision_id", "cutoff_at"]].copy()
    cutoffs["cutoff_at"] = pd.to_datetime(cutoffs["cutoff_at"], utc=True)
    cutoffs = cutoffs.sort_values("cutoff_at")
    result: list[pd.DataFrame] = []
    # Build subject positions once; rescanning the full historical market for
    # every member makes this projection quadratic in the number of assets.
    # Arrow-backed strings may gather the whole chunked array on every take.
    # Sort once, then use contiguous slices (also preserving row provenance).
    source = source.sort_values(["security_sid", "session_date"], kind="mergesort")
    positions = source.groupby("security_sid", sort=False).indices
    for sid in subject_sids:
        index = positions.get(sid)
        native = source.iloc[0:0] if index is None else source.iloc[index[0] : index[-1] + 1]
        if not native["known_at"].is_monotonic_increasing:
            raise SignalAlignmentError(
                "alignment_nonmonotonic_availability_requires_revision_adapter"
            )
        native = native.sort_values(["known_at", "session_date"])
        projected = pd.merge_asof(
            cutoffs,
            native,
            left_on="cutoff_at",
            right_on="known_at",
            direction="backward",
            allow_exact_matches=True,
        )
        projected["security_sid"] = sid
        absent = projected["known_at"].isna()
        stale = (projected["cutoff_at"] - projected["known_at"]) > maximum_age
        projected.loc[absent, "missing_reason"] = "source_not_yet_available"
        projected.loc[stale, "missing_reason"] = "source_stale"
        # A missing latest observation must not be replaced with an older valid one.
        invalid = absent | stale | projected["missing_reason"].notna()
        projected.loc[invalid, "value"] = float("nan")
        result.append(projected)
    return pd.concat(result, ignore_index=True)
