from datetime import UTC, datetime
from types import SimpleNamespace as N
from unittest.mock import MagicMock
from uuid import uuid4

from style_rotation.data.ingestion.compatibility_references import pending_reference_replacements
from style_rotation.persistence.publication_lock import lock_key
from style_rotation.runtime.task_policy import failure_state


def test_completion_uses_canonical_reference_and_does_not_publish(monkeypatch):
    now = datetime.now(UTC)
    old_binding = N(
        dataset_role="benchmark", dataset_revision_id=uuid4(), coverage_start=1, coverage_end=3
    )
    source = N(
        dataset_role="benchmark", dataset_revision_id=uuid4(), coverage_start=1, coverage_end=3
    )
    valuation = N(dataset_role="valuation_market", dataset_revision_id=uuid4())
    old = N(
        bindings=(old_binding,),
        binding=lambda role: valuation if role == "valuation_market" else old_binding,
    )
    new = N(
        bindings=(source,), binding=lambda role: valuation if role == "valuation_market" else source
    )
    engine = MagicMock()
    engine.url.database = "style_rotation_v030_candidate"
    engine.connect.return_value.__enter__.return_value.execute.return_value.all.return_value = [
        (old_binding.dataset_revision_id, now),
        (source.dataset_revision_id, now),
    ]
    monkeypatch.setattr(
        "style_rotation.data.canonical_references.canonical_reference_targets",
        lambda *a: {"benchmark": old_binding},
    )
    assert pending_reference_replacements(engine, old, new) == {}
    monkeypatch.setattr(
        "style_rotation.data.canonical_references.canonical_reference_targets",
        lambda *a: {"benchmark": source},
    )
    assert pending_reference_replacements(engine, old, new) == {"benchmark": source}
    engine.begin.assert_not_called()


def test_publication_failure_is_blocked_but_dependency_wait_retries():
    assert (
        failure_state("research", ValueError("task_publication_verification_failed")) == "blocked"
    )
    assert failure_state("backtest", LookupError("asset_history_not_ready")) == "retry"
    assert lock_key("same") == lock_key("same")
    assert lock_key("different") != lock_key("same")


def test_same_manifest_concurrent_publish_is_complete(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from style_rotation.factor.materialization import (
        FactorMaterializationRequest,
        FactorMaterializationService,
    )
    from style_rotation.factor.revision import load_factor_manifest, write_factor_manifest
    from tests.unit.test_v024_factor_materialization import _inputs, _Publisher

    result = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "source"
    ).materialize(_inputs(), FactorMaterializationRequest(definition_ids=("core.total_return.w5",)))
    manifest = load_factor_manifest(result.datasets[0].manifest_path)
    target = tmp_path / "shared.json"
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda _: write_factor_manifest(target, manifest), range(8)))
    assert load_factor_manifest(target) == manifest
    assert not list(tmp_path.glob("*.tmp"))
