from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

import style_rotation.v023.etf_quality as quality_module
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.v023.etf_manifest import load_exact20_etf_manifest
from style_rotation.v023.etf_quality import (
    CANONICAL_FINGERPRINT,
    Exact20QualityBuilder,
    verify_quality_artifact,
)

MANIFEST_PATH = Path("v0.23/manifests/us_etf_exact20_v1.json")
FORMAL_CALENDAR = Path("artifacts/etf_exact20_formal_exports/v023_wp3_formal_xnys_v5.readonly.csv")
ACTUAL_QUALITY = Path("v0.23/artifacts/etf_exact20_quality_wp3")


def _row(member: Any, session_date: str = "2026-06-30") -> dict[str, Any]:
    source_id = f"source-{member.symbol}"
    payload_hash = (member.symbol.lower() * 64)[:64]
    ohlcv = {"open": "100", "high": "101", "low": "99", "close": "100", "volume": "10"}
    return {
        "symbol": member.symbol,
        "security_id": str(member.security_id),
        "session_date": session_date,
        "currency": "USD",
        "source_snapshot_id": source_id,
        "source_payload_sha256": payload_hash,
        "cleaning_version": "v0.23.etf_exact20_canonical.v1",
        "row_fingerprint": "f" * 64,
        "provider_split_normalized_ohlcv": deepcopy(ohlcv),
        "raw_as_traded_ohlcv": deepcopy(ohlcv),
        "split_adjusted_ohlcv": deepcopy(ohlcv),
        "raw_as_traded_reconstruction": {
            "future_cumulative_split_factor": "1",
            "volume_integer_exact": True,
            "resolution": "exact",
        },
        "cash_distributions": {"dividend": "0", "capital_gain": "0"},
        "split_event": {"ratio": "0", "kind": "none", "applied_to_total_return": False},
        "period_total_return": None,
        "total_return_index": "1",
        "provider_adj_close": "100",
        "provider_adjclose_return_diff_bps": None,
        "action_lineage": [],
    }


def _fake_input(
    tmp_path: Path,
    *,
    mutate: Callable[[list[dict[str, Any]], dict[str, Any]], None] | None = None,
) -> tuple[Path, Any]:
    manifest = load_exact20_etf_manifest(MANIFEST_PATH)
    root = tmp_path / "canonical"
    partitions = []
    actions = {"actions": []}
    for member in manifest.members:
        rows = [_row(member)]
        if member.symbol == "SPY" and mutate is not None:
            mutate(rows, actions)
        relative = Path("canonical") / f"{member.symbol}.jsonl.gz"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, sort_keys=True) + "\n")
        partitions.append(
            {
                "symbol": member.symbol,
                "security_id": str(member.security_id),
                "source_snapshot_id": f"source-{member.symbol}",
                "source_payload_sha256": (member.symbol.lower() * 64)[:64],
                "path": relative.as_posix(),
                "row_count": len(rows),
            }
        )
    (root / "actions.json").write_text(json.dumps(actions), encoding="utf-8")
    (root / "canonical-manifest.v1.json").write_text(
        json.dumps(
            {
                "dataset_fingerprint": CANONICAL_FINGERPRINT,
                "raw_batch_fingerprint": "b" * 64,
                "dataset_key": "us_etf_daily_market_exact20",
                "version_number": 1,
                "row_count": sum(item["row_count"] for item in partitions),
                "partitions": partitions,
            }
        ),
        encoding="utf-8",
    )
    return root, manifest


def _build_fake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutate: Callable[[list[dict[str, Any]], dict[str, Any]], None] | None = None,
    manifest_mutate: Callable[[Any], Any] | None = None,
) -> dict[str, Any]:
    root, manifest = _fake_input(tmp_path, mutate=mutate)
    if manifest_mutate is not None:
        manifest = manifest_mutate(manifest)
    monkeypatch.setattr(
        quality_module,
        "verify_canonical_artifact",
        lambda *_args, **_kwargs: {"dataset_fingerprint": CANONICAL_FINGERPRINT},
    )
    calendar_stable = {
        "contract_version": "test-calendar",
        "sessions": ["2026-06-26", "2026-06-29", "2026-06-30"],
    }
    calendar = {
        **calendar_stable,
        "calendar_fingerprint": sha256_hexdigest(calendar_stable),
    }
    monkeypatch.setattr(Exact20QualityBuilder, "_calendar_document", lambda _self: calendar)
    return Exact20QualityBuilder(
        canonical_artifact=root,
        manifest=manifest,
        formal_calendar_csv=FORMAL_CALENDAR,
        output=tmp_path / "quality",
    ).build()


@pytest.mark.parametrize(
    ("rule", "mutate"),
    [
        ("duplicate_date", lambda rows, _a: rows.append(deepcopy(rows[0]))),
        (
            "non_xnys_session",
            lambda rows, _a: rows[0].__setitem__("session_date", "2026-06-28"),
        ),
        (
            "prelisting_observation",
            lambda rows, _a: rows[0].__setitem__("session_date", "1990-01-02"),
        ),
        (
            "required_field_null",
            lambda rows, _a: rows[0].__setitem__("provider_adj_close", None),
        ),
        (
            "nonpositive_ohlc",
            lambda rows, _a: rows[0]["split_adjusted_ohlcv"].__setitem__("close", "0"),
        ),
        (
            "ohlc_envelope_error",
            lambda rows, _a: rows[0]["raw_as_traded_ohlcv"].__setitem__("high", "90"),
        ),
        (
            "negative_volume",
            lambda rows, _a: rows[0]["split_adjusted_ohlcv"].__setitem__("volume", "-1"),
        ),
        (
            "identity_or_lineage_mismatch",
            lambda rows, _a: rows[0].__setitem__("security_id", "wrong"),
        ),
        (
            "severe_provider_adjclose_mismatch",
            lambda rows, _a: rows[0].__setitem__("provider_adjclose_return_diff_bps", "26"),
        ),
        (
            "critical_missing_bar",
            lambda rows, _a: rows.insert(0, {**deepcopy(rows[0]), "session_date": "2026-06-26"}),
        ),
    ],
)
def test_hard_error_rules_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rule: str,
    mutate: Callable[[list[dict[str, Any]], dict[str, Any]], None],
) -> None:
    report = _build_fake(tmp_path, monkeypatch, mutate)
    assert report["gate_status"] == "failed"
    assert report["error_count"] > 0
    assert rule in {item["rule_code"] for item in report["findings"]}


def test_illegal_action_and_unresolved_review_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def mutate(rows: list[dict[str, Any]], actions: dict[str, Any]) -> None:
        rows.insert(0, {**deepcopy(rows[0]), "session_date": "2026-06-29"})
        rows[0]["raw_as_traded_ohlcv"]["close"] = "10"
        actions["actions"].append(
            {
                "symbol": "SPY",
                "effective_date": "2026-06-30",
                "cash_dividend": "-1",
                "capital_gain_distribution": "0",
                "split_ratio": "-1",
                "split_kind": "split",
                "action_fingerprint": "a" * 64,
            }
        )

    report = _build_fake(tmp_path, monkeypatch, mutate)
    rules = {item["rule_code"] for item in report["findings"]}
    assert "illegal_corporate_action_value" in rules
    assert "raw_price_10x_100x_jump" in rules
    assert report["gate_status"] == "failed"
    assert report["unresolved_review_count"] > 0


def test_zero_volume_is_session_scoped_and_not_a_permanent_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = _build_fake(
        tmp_path,
        monkeypatch,
        lambda rows, _a: rows[0]["split_adjusted_ohlcv"].__setitem__("volume", "0"),
    )
    zero = next(item for item in report["findings"] if item["rule_code"] == "zero_volume")
    assert zero["resolution"]["resolution_key"] == "session_only_zero_volume"
    assert report["gate_status"] == "passed"
    assert report["summaries"][0]["zero_volume_count"] == 1
    assert "resets_consecutive_504_streak" in report["summaries"][0]["eligibility_policy"]


def test_special_subtype_mixture_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def mutate_manifest(manifest: Any) -> Any:
        member = manifest.members[0].model_copy(update={"subtype": "leveraged"})
        return manifest.model_copy(update={"members": (member, *manifest.members[1:])})

    report = _build_fake(tmp_path, monkeypatch, manifest_mutate=mutate_manifest)
    assert report["gate_status"] == "failed"
    assert "special_etp_subtype_mixed_into_exact20" in {
        item["rule_code"] for item in report["findings"]
    }


def test_actual_quality_artifact_is_closed_and_offline_verifiable() -> None:
    verified = verify_quality_artifact(ACTUAL_QUALITY)
    assert verified["gate_status"] == "passed"
    assert verified["error_count"] == 0
    assert verified["unresolved_review_count"] == 0
    assert verified["review_count"] == 125
