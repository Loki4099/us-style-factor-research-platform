import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from refresh_v024_production_asset_pool import _assess_shared_production_rate, _resolve_lane_context
from sqlalchemy import create_engine

from style_rotation.data.rate_publication import canonical_rate_quality

pytestmark = pytest.mark.integration


def test_both_us_lanes_resolve_stable_origin_and_repeated_assessment():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database disabled")
    engine = create_engine(
        json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"],
        hide_parameters=True,
    )
    try:
        captured = []

        class Capture:
            def record_dataset_assessment(self, assessment):
                captured.append(assessment)

        bindings = [
            _resolve_lane_context(engine, lane)["shared_research_bindings"]["treasury_3mo"]
            for lane in ("us_etf_exact20", "us_stock_sp500")
        ]
        for binding in bindings:
            assert binding["quality_assessment_id"] == canonical_rate_quality(
                engine, binding["dataset_revision_id"]
            )
            for _ in range(2):
                _assess_shared_production_rate(
                    Capture(),
                    binding,
                    target_session=date(2026, 10, 6),
                    assessed_at=datetime.now(UTC),
                )
        assert len(captured) == 4
        for offset, binding in zip((0, 2), bindings, strict=True):
            a, repeated = captured[offset : offset + 2]
            assert a.quality_assessment_id == repeated.quality_assessment_id
            assert a.assessment_fingerprint == repeated.assessment_fingerprint
            assert str(a.quality_assessment_id) != str(binding["quality_assessment_id"])
            assert a.finding_document["source_research_quality_assessment_id"] == str(
                binding["quality_assessment_id"]
            )
        # Separate dated source revisions need separate assessments, whereas
        # identical source revisions must reuse exactly the same assessment.
        same_source = bindings[0]["dataset_revision_id"] == bindings[1]["dataset_revision_id"]
        assert (
            captured[0].quality_assessment_id == captured[2].quality_assessment_id
        ) == same_source
    finally:
        engine.dispose()
