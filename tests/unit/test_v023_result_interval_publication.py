from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from style_rotation.config.result_product_optimization import load_result_interval_policy
from style_rotation.experiment.result_interval_publication import (
    build_result_interval_diagnostic_document,
)


def test_bundle_derives_four_windows_from_one_frozen_path() -> None:
    sessions = [
        date(2015, 8, 24),
        date(2016, 8, 25),
        date(2021, 8, 25),
        date(2022, 8, 25),
        date(2025, 8, 22),
        date(2025, 8, 25),
        date(2026, 8, 25),
    ]
    result_document = {
        "net_path": [
            {"session_date": session.isoformat(), "normalized_value": value}
            for session, value in zip(
                sessions,
                ("1", "1.1", "1.4", "1.3", "1.75", "1.8", "2"),
                strict=True,
            )
        ],
        "benchmark_net_path": [
            {"session_date": session.isoformat(), "normalized_value": value}
            for session, value in zip(
                sessions,
                ("1", "1.05", "1.3", "1.4", "1.58", "1.6", "1.7"),
                strict=True,
            )
        ],
    }
    reserve = {session: Decimal("0") for session in sessions[1:]}

    document = build_result_interval_diagnostic_document(
        result_document=result_document,
        reserve_returns=reserve,
        as_of_date=sessions[-1],
        policy=load_result_interval_policy(),
    )

    assert document["as_of_date"] == "2026-08-25"
    assert [window["window_key"] for window in document["windows"]] == [
        "full_history",
        "trailing_10_years",
        "trailing_4_years",
        "trailing_1_year",
    ]
    assert document["windows"][0]["resolved_start"] == "2015-08-24"
    assert document["windows"][1]["normalization_nav_date"] == "2015-08-24"
    assert document["windows"][2]["normalization_nav_date"] == "2021-08-25"
    assert document["windows"][3]["normalization_nav_date"] == "2025-08-22"
    assert document["windows"][2]["strategy"]["metrics"]["cagr"]["value"] is not None


def test_bundle_marks_ten_year_window_unavailable_without_rerun() -> None:
    result_document = {
        "net_path": [
            {"session_date": "2022-08-25", "normalized_value": "1"},
            {"session_date": "2026-08-25", "normalized_value": "1.2"},
        ],
        "benchmark_net_path": [
            {"session_date": "2022-08-25", "normalized_value": "1"},
            {"session_date": "2026-08-25", "normalized_value": "1.1"},
        ],
    }

    document = build_result_interval_diagnostic_document(
        result_document=result_document,
        reserve_returns={date(2026, 8, 25): Decimal("0")},
        as_of_date=date(2026, 8, 25),
        policy=load_result_interval_policy(),
    )

    ten_year = document["windows"][1]
    assert ten_year["availability_status"] == "excluded"
    assert ten_year["exclusion_reason"] == "insufficient_history"
    assert ten_year["strategy"] is None


def test_publication_uses_the_canonical_artifact_dataset_fingerprint() -> None:
    source = Path(
        "src/style_rotation/experiment/result_interval_publication.py"
    ).read_text(encoding="utf-8")

    assert "publication.dataset_fingerprint" not in source
    assert "reserve_dataset_artifact.semantic_fingerprint" in source
    assert "context.reserve_dataset_artifact_id" in source
