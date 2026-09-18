import json
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.experiment.framework_session import FrameworkSubmit
from style_rotation.product.framework_promotion import (
    FrameworkPromotionRequest,
    production_selection,
    promote_framework,
)
from style_rotation.product.promotion import ProductPromotionError, ProductPromotionService
from tests.unit.test_v025_framework_session import request
from tests.unit.test_v025_framework_session import service as service


def test_framework_promotes_both_costs_with_full_evidence_and_fixed_sources(
    service, tmp_path, monkeypatch
):
    import style_rotation.product.framework_promotion as module

    lanes = dict(PRODUCTION_LANES)
    lanes["fixture"] = replace(
        PRODUCTION_LANES["us_etf_exact20"],
        research_source_channel="research_fixture",
        activation_channel="production_fixture",
    )
    lanes["source"] = replace(
        PRODUCTION_LANES["us_etf_exact20"],
        research_source_channel="research_source",
        activation_channel="production_source",
    )
    monkeypatch.setattr(module, "PRODUCTION_LANES", lanes)
    monkeypatch.setattr(
        module,
        "_research_quality_document",
        lambda *a, **kw: {
            "gate": str(kw["quality_gate_id"]),
            "warning_codes": ["historical_membership_retrospective"],
        },
    )
    compiled = service.compile(request(), actor="one")
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    service.lane.submit(lambda: None).result(timeout=20)
    path = service.result(task.task_id, actor="one").paths[0]
    trace = service.scheduler.get(task.task_id).result.targets[0].trace
    trace["selection_warnings"] = [
        ["selection_fixture_warning"] if i == 0 else float("nan")
        for i in range(len(trace))
    ]
    promotion = ProductPromotionService(
        SimpleNamespace(connect=lambda: nullcontext(None)), product_root=tmp_path / "products"
    )
    monkeypatch.setattr(promotion, "_persist", lambda prepared, definition: prepared)
    req = FrameworkPromotionRequest(
        definition={"product_key": "fixture_product", "display_name": "Fixture"},
        source_result_id=path.result_id,
        user_confirmation=True,
    )
    prepared = promote_framework(promotion, service, task.task_id, req, actor="one")
    assert len(prepared.evidence.partitions) == 2
    assert "selection_fixture_warning" in prepared.evidence.warning_codes
    assert "historical_membership_retrospective" in prepared.evidence.warning_codes
    config = prepared.version.resolved_configuration
    assert config["framework_selection"]["investment"]["activation_channel"] == "production_fixture"
    assert (
        config["framework_selection"]["branches"][0]["signals"]["sources"][0]["activation_channel"]
        == "production_source"
    )
    root = tmp_path / "products" / "fixture_product" / prepared.version.semantic_fingerprint
    for name in config["complete_evidence_files"]:
        assert (root / name).is_file()
    complete = json.loads(
        (root / "complete-standard_10bps_per_side.json").read_text(encoding="utf-8")
    )
    assert complete["holdings"] and complete["daily_path"] and complete["targets"]
    again = promote_framework(promotion, service, task.task_id, req, actor="one")
    assert again.version.semantic_fingerprint == prepared.version.semantic_fingerprint
    (root / "models.json").write_text("broken", encoding="utf-8")
    with pytest.raises(ProductPromotionError, match="attachment_failed_verification"):
        promote_framework(promotion, service, task.task_id, req, actor="one")


def test_unknown_production_source_rejected():
    with pytest.raises(ProductPromotionError, match="production_source_unavailable"):
        production_selection(request().selection)
