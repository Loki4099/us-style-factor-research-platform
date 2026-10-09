from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from style_rotation.experiment.framework_session import FrameworkDraft
from style_rotation.experiment.unified_inputs import resolve_unified_framework_inputs
from style_rotation.product.framework_recommendation import run_framework_due
from style_rotation.product.runtime import _ProductBinding
from tests.unit import test_v026_factor_data as fixtures
from tests.unit.test_v026_factor_execution import selection
from tests.unit.test_v030_dependency_window import compiler

system = fixtures.system


def production(system):
    boundary = system[1]
    boundary.pools = {
        key: replace(pool, profile="production_current") for key, pool in boundary.pools.items()
    }


def runtime(service, system, monkeypatch):
    monkeypatch.setattr("style_rotation.product.validity.record_invalidations", lambda engine: 0)
    monkeypatch.setattr("style_rotation.product.validity.require_valid_product", lambda *args: None)
    from style_rotation.product import run_revision

    from style_rotation.data.universe_identity import canonical_universe_key

    system[1].pools = {
        key: replace(
            pool,
            profile="research_backtest",
            universe_key=canonical_universe_key(pool.universe_key),
        )
        for key, pool in system[1].pools.items()
    }

    monkeypatch.setattr(
        run_revision, "candidate_inputs", lambda engine, **kwargs: {"heads": ["fixed"]}
    )
    from style_rotation.product import signal_inputs
    monkeypatch.setattr(signal_inputs, "signal_candidate_inputs", lambda engine, **kw: run_revision.candidate_inputs(engine, **kw))
    monkeypatch.setattr(signal_inputs, "reusable_signal_run", lambda *a: None)
    monkeypatch.setattr(signal_inputs, "signal_day", lambda config: service.window(FrameworkDraft(selection=config["framework_selection"])).end)
    binding = _ProductBinding(
        "fixture",
        uuid4(),
        "a" * 64,
        {
            "framework_selection": selection(system).model_dump(mode="json"),
            "maximum_signal_age_days": 10,
        },
        (),
    )
    runner = SimpleNamespace(
        _framework_sessions=service,
        _production_refresh=None,
        _engine=SimpleNamespace(url=SimpleNamespace(database="style_rotation_v030_candidate")),
        _unified_framework_inputs=True,
        _start_run=Mock(return_value=(uuid4(), False)),
        _persist_recommendation=Mock(return_value=uuid4()),
        _fail_run=Mock(),
    )
    return runner, binding


def test_product_pins_owned_sources_and_uses_same_inputs_for_publication(
    system, tmp_path, monkeypatch
):
    production(system)
    with compiler(system, tmp_path, monkeypatch) as service:
        runner, binding = runtime(service, system, monkeypatch)
        result = run_framework_due(runner, binding)
        assert result.status == "completed", runner._fail_run.call_args
        document = runner._start_run.call_args.kwargs["input_document"]["unified"]
        assert document["policy"] == "candidate_unified_product_inputs_v1"
        assert document["factor_plan"] and document["source_contexts"]
        record = runner._persist_recommendation.call_args.kwargs["recommendation"]
        assert record.effective_session > record.decision_session
        assert record.data_known_at <= record.decision_cutoff_at
        runner._fail_run.assert_not_called()


def test_product_status_revision_changes_fingerprint_without_pool_change(
    system, tmp_path, monkeypatch
):
    production(system)
    with compiler(system, tmp_path, monkeypatch) as service:
        draft = FrameworkDraft(selection=selection(system))
        first = resolve_unified_framework_inputs(service, draft, profile="production_current")
        assert (
            first.document()
            == resolve_unified_framework_inputs(
                service, draft, profile="production_current"
            ).document()
        )
        assets = service.contexts._unified_assets
        old = assets.status_reference
        new_revision = uuid4()
        monkeypatch.setattr(
            assets,
            "status_reference",
            lambda sid: replace(
                old(sid), source_revision_id=new_revision, source_fingerprint="f" * 64
            ),
        )
        second = resolve_unified_framework_inputs(service, draft, profile="production_current")
        assert first.context.asset_pool_revision_id == second.context.asset_pool_revision_id
        assert first.document() != second.document()


def test_product_rejects_changed_evidence_before_publication(system, tmp_path, monkeypatch):
    production(system)
    with compiler(system, tmp_path, monkeypatch) as service:
        runner, binding = runtime(service, system, monkeypatch)
        from style_rotation.product import framework_recommendation as module

        original = module.prepare_framework_execution

        def changed(*args, **kwargs):
            prepared = original(*args, **kwargs)

            def stale(context):
                raise ValueError("run_context_unified_inputs_changed_recompile")

            monkeypatch.setattr(service.contexts, "require_current_unified_inputs", stale)
            return prepared

        monkeypatch.setattr(module, "prepare_framework_execution", changed)
        result = run_framework_due(runner, binding)
        assert result.status == "failed"
        assert result.failure_code == "run_context_unified_inputs_changed_recompile"
        runner._persist_recommendation.assert_not_called()
        runner._fail_run.assert_called_once()


def test_explicit_product_sources_use_unified_evidence(system, tmp_path, monkeypatch):
    from style_rotation.experiment.factor_session import window_projection

    production(system)
    with compiler(system, tmp_path, monkeypatch) as service:
        document = selection(system).model_dump(mode="json")
        for branch in document["branches"]:
            if branch["framework"] == "timing":
                branch["signals"]["output"] = "equal_weight_analysis_assets"
            for factor in branch["signals"]["factors"]:
                factor["factor_id"] = "core.total_return.w5"
        owned = type(selection(system)).model_validate(document)
        projection = window_projection(service, owned, profile="production_current")
        inputs = resolve_unified_framework_inputs(
            service, FrameworkDraft(selection=projection), profile="production_current"
        )
        assert inputs.resolved is not None
        assert all(c.unified_investment is not None for c in inputs.contexts)
        inputs.require_current(service)


def test_product_never_reuses_old_run_after_member_revision(system, tmp_path, monkeypatch):
    production(system)
    with compiler(system, tmp_path, monkeypatch) as service:
        draft = FrameworkDraft(selection=selection(system))
        first = resolve_unified_framework_inputs(service, draft, profile="production_current")
        assets = service.contexts._unified_assets
        old = assets.membership_reference
        revision = uuid4()
        monkeypatch.setattr(
            assets,
            "membership_reference",
            lambda universe: replace(
                old(universe), membership_revision_id=revision, content_fingerprint="f" * 64
            ),
        )
        with pytest.raises(ValueError, match="membership_changed_recompile"):
            first.require_current(service)
        second = resolve_unified_framework_inputs(service, draft, profile="production_current")
        assert first.context.asset_pool_revision_id == second.context.asset_pool_revision_id
        assert first.document() != second.document()


def test_current_index_snapshot_cannot_replace_historical_pool_members(
    system, tmp_path, monkeypatch
):
    from style_rotation.data.membership_history import MemberInterval

    production(system)
    boundary = system[1]
    boundary.pools = {
        key: replace(pool, membership_mode="current_snapshot")
        for key, pool in boundary.pools.items()
    }
    with compiler(system, tmp_path, monkeypatch) as service:
        assets = service.contexts._unified_assets
        old = assets.membership_reference
        missing = uuid4()
        monkeypatch.setattr(
            assets,
            "membership_reference",
            lambda universe: replace(
                old(universe),
                intervals=(*old(universe).intervals, MemberInterval(missing, system[4][0].date())),
            ),
        )
        with pytest.raises(ValueError, match="unified_asset_metadata_incomplete"):
            resolve_unified_framework_inputs(
                service, FrameworkDraft(selection=selection(system)), profile="production_current"
            )


def test_enabled_experiment_entry_and_window_use_same_unified_evidence(
    system, tmp_path, monkeypatch
):
    with compiler(system, tmp_path, monkeypatch) as service:
        service.unified_inputs = True
        draft = FrameworkDraft(selection=selection(system))
        window, _, _ = service._resolve_window(draft)
        compiled = service.compile(draft, actor="candidate")
        assert compiled.start == window.first_decision_session
        assert compiled.end == window.result_end_session
        plan = service.plans[compiled.compiled_id]
        assert plan.resolved.investment.unified_investment is not None
        assert all(c.unified_investment is not None for c in plan.owned_contexts)


def test_production_index_uses_canonical_history_for_owned_factor_sources(
    system, tmp_path, monkeypatch
):
    production(system)
    with compiler(system, tmp_path, monkeypatch) as service:
        assets = service.contexts._unified_assets
        historical = assets.pool
        canonical = historical.universe_definition_id
        current = replace(
            historical,
            universe_key="sp500_current_production",
            universe_definition_id=uuid4(),
            membership_mode="current_snapshot",
        )
        service.pools.pools[historical.activation_channel] = current
        monkeypatch.setattr(
            assets,
            "universe_id",
            lambda key: canonical if key == "sp500_historical_free_research" else None,
            raising=False,
        )
        original = assets.membership_reference
        reads = []

        def reference(universe):
            assert universe == canonical
            reads.append(universe)
            return original(universe)

        monkeypatch.setattr(assets, "membership_reference", reference)
        # Product execution now resolves the full canonical bundle for both consumers.
        service.pools.pools[historical.activation_channel] = historical
        runner, binding = runtime(service, system, monkeypatch)
        result = run_framework_due(runner, binding)
        assert result is not None
        runner._persist_recommendation.assert_called_once()
        runner._fail_run.assert_not_called()
        assert reads and set(reads) == {canonical}
