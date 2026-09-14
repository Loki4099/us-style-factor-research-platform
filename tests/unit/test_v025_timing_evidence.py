from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from style_rotation.experiment.runtime import ExperimentTimingBinding
from style_rotation.product.promotion import ProductPromotionError, _resolve_cohort
from style_rotation.product.timing_evidence import (
    TimingEvidenceStore,
    TimingResearchEvidence,
    capture_timing_evidence,
)
from tests.unit.test_v024_strategy_experiment_runtime import _fixture, _pipeline_fixture
from tests.unit.test_v025_timing_integration import _method, _stream


@pytest.fixture
def completed(tmp_path):
    runtime, plan, _, _, _ = _pipeline_fixture(tmp_path)
    inputs, _ = _fixture()
    method = _method()
    stream = _stream(inputs, method)
    result = runtime.run(
        replace(
            plan,
            timing_bindings=tuple(
                ExperimentTimingBinding(branch.cell_request_id, method, stream)
                for branch in plan.branches
            ),
        )
    )
    result.signals.manifest_path.write_text(
        json.dumps(
            {
                "materialization_id": result.signals.materialization_id,
                "dataset_id": str(result.signals.dataset_id),
                "signal_bindings": [
                    {
                        "signal_definition_id": "signal",
                        "source_factor_definition_id": "core.total_return.w5",
                        "transformation_fingerprint": "a" * 64,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return SimpleNamespace(status="completed", result=result, promotion_allowed=True), inputs


def test_cost_cohorts_separate_floors_and_unscaled_parent(completed):
    snapshot, _ = completed
    cells = snapshot.result.cells
    selected = cells[0]
    pair = _resolve_cohort(cells, selected.experiment_run_id)
    half = tuple(replace(cell, timing=replace(cell.timing, method=_method("f50"))) for cell in pair)
    unscaled = tuple(replace(cell, timing=None) for cell in pair)
    assert _resolve_cohort((*cells, *half, *unscaled), selected.experiment_run_id) == pair
    with pytest.raises(ProductPromotionError, match="exact_cost_cohort"):
        _resolve_cohort((pair[0], half[1]), selected.experiment_run_id)


def test_archive_restarts_without_experiment_or_registry(completed, tmp_path):
    snapshot, inputs = completed
    evidence = capture_timing_evidence(
        snapshot,
        source_experiment_run_id=snapshot.result.cells[0].experiment_run_id,
        inputs=inputs,
    )
    pair = _resolve_cohort(snapshot.result.cells, snapshot.result.cells[0].experiment_run_id)
    stress = capture_timing_evidence(
        snapshot,
        source_experiment_run_id=pair[1].experiment_run_id,
        inputs=inputs,
    )
    assert evidence.fingerprint == stress.fingerprint
    store = TimingEvidenceStore(tmp_path / "product-owned")
    path = store.save(evidence)
    assert store.save(evidence) == path
    snapshot.result.signals.manifest_path.unlink()
    expected = evidence.restore_overlay()
    # A new store loads only owned bytes and the pinned fingerprint.
    restored = TimingEvidenceStore(store.root).load(evidence.fingerprint)
    assert restored.restore_overlay() == expected
    assert restored.cost_paths == evidence.cost_paths
    assert restored.model_request == evidence.model_request
    assert restored.signal_bindings == evidence.signal_bindings
    assert restored.status == "research_evidence_only"
    assert list(store.root.iterdir()) == [path]


@pytest.mark.parametrize("change", ["floor", "event", "parent", "cost", "calendar"])
def test_archive_rejects_inconsistent_reconstruction(completed, change):
    snapshot, inputs = completed
    evidence = capture_timing_evidence(
        snapshot,
        source_experiment_run_id=snapshot.result.cells[0].experiment_run_id,
        inputs=inputs,
    )
    document = evidence.model_dump(mode="json")
    if change == "floor":
        document["method"] = _method("f50").model_dump(mode="json")
    elif change == "event":
        document["events"][0]["state_after"] = "defensive"
    elif change == "parent":
        document["parent_targets"][0]["asset_weights"][0][1] = "0.1"
    elif change == "cost":
        document["cost_paths"].pop()
    else:
        document["calendar"].pop(20)
    with pytest.raises(ValueError):
        TimingResearchEvidence.model_validate(document)


def test_archive_rejects_payload_changes_and_path_escape(completed, tmp_path):
    snapshot, inputs = completed
    evidence = capture_timing_evidence(
        snapshot,
        source_experiment_run_id=snapshot.result.cells[0].experiment_run_id,
        inputs=inputs,
    )
    store = TimingEvidenceStore(tmp_path / "owned")
    path = store.save(evidence)
    document = json.loads(path.read_text("utf-8"))
    document["metrics"]["changed"] = True
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="payload_identity"):
        store.load(evidence.fingerprint)
    with pytest.raises(ValueError, match="payload_identity"):
        store.save(evidence)
    with pytest.raises(ValueError, match="fingerprint_is_invalid"):
        store.load("../escape")


def test_capture_rejects_incomplete_task_before_archive(completed):
    snapshot, inputs = completed
    snapshot.promotion_allowed = False
    with pytest.raises(ProductPromotionError, match="complete_experiment"):
        capture_timing_evidence(
            snapshot,
            source_experiment_run_id=snapshot.result.cells[0].experiment_run_id,
            inputs=inputs,
        )


def test_archive_concurrent_publication_is_immutable(completed, tmp_path):
    snapshot, inputs = completed
    evidence = capture_timing_evidence(
        snapshot,
        source_experiment_run_id=snapshot.result.cells[0].experiment_run_id,
        inputs=inputs,
    )
    store = TimingEvidenceStore(tmp_path / "owned")
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = tuple(pool.map(lambda _: store.save(evidence), range(4)))
    assert len(set(paths)) == 1
    assert list(store.root.iterdir()) == [paths[0]]
    assert store.load(evidence.fingerprint).fingerprint == evidence.fingerprint


def test_archive_failed_publication_leaves_no_partial_file(completed, tmp_path, monkeypatch):
    snapshot, inputs = completed
    evidence = capture_timing_evidence(
        snapshot,
        source_experiment_run_id=snapshot.result.cells[0].experiment_run_id,
        inputs=inputs,
    )
    store = TimingEvidenceStore(tmp_path / "owned")

    def fail(*_):
        raise OSError("injected publication failure")

    monkeypatch.setattr("style_rotation.product.timing_evidence.os.link", fail)
    with pytest.raises(OSError, match="injected"):
        store.save(evidence)
    assert list(store.root.iterdir()) == []
