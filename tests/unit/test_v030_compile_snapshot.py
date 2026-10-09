# ruff: noqa: F811
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pandas as pd
import pytest

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.data.asset_availability import AssetStatusInterval, AssetStatusReference
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.security_history import SecurityHistoryReference
from style_rotation.data.unified import AssetDataReference
from style_rotation.experiment.framework_inputs import FrameworkInputSnapshot, _subjects
from style_rotation.experiment.framework_session import FrameworkSubmit
from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility
from style_rotation.factor.library_catalog import load_factor_registry
from tests.unit.test_v025_framework_session import request, service  # noqa: F401


class Assets:
    def __init__(self, boundary, sessions):
        self.boundary, self.sessions = boundary, sessions

    def asset_identities(self, security_sids):
        from style_rotation.data.asset_selection import AssetIdentity, ListingIdentity

        states = {s.security_sid: s for s in self.boundary.pool.asset_states}
        return tuple(
            AssetIdentity(
                sid,
                states[sid].security_key if sid in states else None,
                None,
                states[sid].instrument_family if sid in states else None,
                (
                    ListingIdentity(
                        states[sid].listing_sid,
                        states[sid].market_key,
                        states[sid].venue_mic,
                        states[sid].currency,
                        states[sid].calendar_key,
                        states[sid].effective_from,
                        states[sid].effective_to,
                    ),
                )
                if sid in states
                else (),
            )
            for sid in sorted(security_sids, key=str)
        )

    def membership_reference(self, universe):
        from style_rotation.data.membership_history import MemberInterval, MembershipReference

        return MembershipReference(
            universe,
            UUID(int=102),
            "c" * 64,
            self.sessions[0],
            self.sessions[-1],
            datetime(2026, 9, 3, tzinfo=UTC),
            tuple(
                MemberInterval(sid, self.sessions[0], self.sessions[-1] + timedelta(days=1))
                for sid in sorted(
                    {s.security_sid for s in self.boundary.pool.asset_states}, key=str
                )
            ),
        )

    def _candidate(self):
        pass

    def security_reference(self, sid, *, as_of, known_at):
        state = next(s for s in self.boundary.pool.asset_states if s.security_sid == sid)
        part = AssetDataReference(
            sid,
            state.listing_sid,
            "market_daily_bar",
            UUID(int=100),
            "a" * 64,
            datetime(2026, 9, 3, tzinfo=UTC),
        )
        return SecurityHistoryReference(sid, as_of, known_at, (part,), ())

    def read_security(self, ref):
        frame = self.boundary.inputs.frame("valuation_market")
        frame = frame.loc[frame.security_sid.astype(str) == str(ref.security_sid)].copy()
        return frame.assign(close_as_traded=frame.close_adj)

    def status_reference(self, sid):
        return AssetStatusReference(
            sid,
            "fixture",
            UUID(int=101),
            "b" * 64,
            datetime(2026, 9, 3, tzinfo=UTC),
            (
                AssetStatusInterval(
                    self.sessions[0],
                    datetime(2027, 1, 1).date(),
                    True,
                    True,
                    True,
                    False,
                    None,
                    (),
                ),
            ),
        )


def bundle(service):
    draft = request()
    branch = draft.selection.branches[0]
    source = branch.signals.sources[0]
    pools = tuple(
        service.pools.resolve(profile="research_backtest", activation_channel=c)
        for c in (draft.selection.investment.activation_channel, source.activation_channel)
    )
    sessions = tuple(
        sorted(set(pd.to_datetime(service.pools.inputs.frame("calendar").session_date).dt.date))
    )
    assets = Assets(service.pools, sessions)
    service.contexts._unified_assets = assets
    known = datetime(2026, 10, 1, tzinfo=UTC)
    definitions = {d.definition_id: d for d in load_factor_registry().definitions}
    history = max(
        definitions[f.definition_id].history.input_history_sessions for f in branch.signals.factors
    )
    quality = current_research_method_registry().experiment_window_policy.quality_floor

    def qualify(pool, selected, history, model):
        _, sids = _subjects(pool, selected)
        selection = InvestmentScope("manual_members", security_sids=sids).timeline(
            None, start=sessions[0], end=sessions[-1]
        )
        return resolve_investment_eligibility(
            assets,
            selection,
            known_at=known,
            sessions=sessions,
            factor_history_sessions=history,
            model_readiness_sessions=model,
            minimum_strategy_population=1,
            minimum_factor_coverage_ratio=float(quality.minimum_factor_coverage_ratio),
            minimum_member_coverage_ratio=0.0,
        )

    inputs = (
        ("investment", qualify(pools[0], draft.selection.investment.selection, 0, 0)),
        (
            f"{branch.framework}:{source.source_key}",
            qualify(
                pools[1], source.selection, history, branch.rule.minimum_reference_observations
            ),
        ),
    )
    return draft, FrameworkInputSnapshot(pools, inputs, known)


def forbid_heads(service, monkeypatch):
    original = service.pools.resolve

    def resolve(**kw):
        assert kw.get("asset_pool_revision_id") is not None, "unexpected mutable head read"
        return original(**kw)

    monkeypatch.setattr(service.pools, "resolve", resolve)


def test_unified_snapshot_compiles_and_executes_all_branches_without_pool_heads(
    service, monkeypatch
):
    draft, snapshot = bundle(service)
    forbid_heads(service, monkeypatch)
    compiled = service.compile(draft, actor="snapshot", input_snapshot=snapshot)
    plan = service.plans[compiled.compiled_id]
    assert plan.resolved.investment.unified_investment == snapshot.investment("investment")
    assert all(
        s.context.unified_investment is not None for b in plan.resolved.branches for s in b.sources
    )
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="snapshot"
    )
    service.lane.submit(lambda: None).result(timeout=30)
    assert service.get(task.task_id, actor="snapshot").status == "completed"


def test_default_compile_reuses_window_pool_versions(service, monkeypatch):
    original = service._resolve_window

    def resolve(*args, **kwargs):
        result = original(*args, **kwargs)
        forbid_heads(service, monkeypatch)
        return result

    monkeypatch.setattr(service, "_resolve_window", resolve)
    assert service.compile(request(), actor="fixed").compiled_id


def test_partial_unified_snapshot_cannot_fall_back_to_legacy(service):
    draft, snapshot = bundle(service)
    with pytest.raises(ValueError, match="input_scope_differs"):
        service.compile(
            draft,
            actor="x",
            input_snapshot=replace(snapshot, unified_inputs=snapshot.unified_inputs[:1]),
        )


def test_wrong_preparation_requirements_cannot_override_contract(service):
    draft, snapshot = bundle(service)
    key, item = snapshot.unified_inputs[1]
    bad = replace(item, qualification=replace(item.qualification, factor_history_sessions=0))
    with pytest.raises(ValueError, match="qualification_contract_mismatch"):
        service.compile(
            draft,
            actor="x",
            input_snapshot=replace(
                snapshot, unified_inputs=(snapshot.unified_inputs[0], (key, bad))
            ),
        )


def test_missing_pinned_pool_never_fetches_current_head(service, monkeypatch):
    draft, snapshot = bundle(service)
    forbid_heads(service, monkeypatch)
    with pytest.raises(ValueError, match="pool_scope_missing"):
        service.compile(
            draft, actor="x", input_snapshot=replace(snapshot, pools=snapshot.pools[:1])
        )


def test_unified_signals_reject_old_pool_only_fingerprint(service):
    draft, snapshot = bundle(service)
    compiled = service.compile(draft, actor="x", input_snapshot=snapshot)
    source = service.plans[compiled.compiled_id].resolved.branches[0].sources[0]
    inputs = service.contexts.load_required_inputs(source.context)
    factors = service.factors.materialize(inputs, source.factor_request)
    wrong = tuple(
        v.model_copy(
            update={"asset_context_fingerprint": source.context.asset_pool_release_fingerprint}
        )
        for v in source.signal_views
    )
    with pytest.raises(ValueError, match="signal_asset_context_differs"):
        service.signals.materialize(factors, signal_views=wrong)


def test_catalog_scope_mismatch_is_reported_instead_of_dropping_member(service):
    from style_rotation.data.membership_history import MemberInterval

    draft, snapshot = bundle(service)
    key, item = snapshot.unified_inputs[0]
    q = item.qualification
    changed_selection = replace(
        q.selection,
        intervals=(*q.selection.intervals, MemberInterval(UUID(int=999), q.sessions[0], None)),
    )
    changed = replace(item, qualification=replace(q, selection=changed_selection))
    with pytest.raises(ValueError, match="unified_catalog_selection_scope_differs"):
        service.compile(
            draft,
            actor="x",
            input_snapshot=replace(
                snapshot, unified_inputs=((key, changed), *snapshot.unified_inputs[1:])
            ),
        )


def test_snapshot_cannot_hide_an_interior_calendar_session(service):
    draft, snapshot = bundle(service)
    key, item = snapshot.unified_inputs[0]
    q = item.qualification
    changed = replace(item, qualification=replace(q, sessions=q.sessions[:2] + q.sessions[3:]))
    with pytest.raises(ValueError, match="calendar_evidence_differs"):
        service.compile(
            draft,
            actor="x",
            input_snapshot=replace(
                snapshot, unified_inputs=((key, changed), *snapshot.unified_inputs[1:])
            ),
        )


def test_automatic_snapshot_compiles_and_executes_without_hand_built_evidence(service):
    draft, _ = bundle(service)  # Configure only the fake asset gateway.
    compiled = service.compile_unified(draft, actor="automatic")
    plan = service.plans[compiled.compiled_id]
    assert plan.resolved.investment.unified_investment is not None
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="automatic"
    )
    service.lane.submit(lambda: None).result(timeout=30)
    assert service.get(task.task_id, actor="automatic").status == "completed"


def test_automatic_snapshot_reuses_same_asset_heads_across_branches(service, monkeypatch):
    from style_rotation.experiment.framework_snapshot import build_framework_snapshot

    draft, _ = bundle(service)
    source_selection = draft.selection.branches[0].signals.sources[0].selection
    draft = draft.model_copy(
        update={
            "selection": draft.selection.model_copy(
                update={
                    "investment": draft.selection.investment.model_copy(
                        update={"selection": source_selection}
                    )
                }
            )
        }
    )
    assets = service.contexts._unified_assets
    prices, statuses = [], []
    price, status = assets.security_reference, assets.status_reference

    def pin_price(sid, **kwargs):
        prices.append((sid, kwargs["as_of"]))
        return price(sid, **kwargs)

    def pin_status(sid):
        statuses.append(sid)
        return status(sid)

    monkeypatch.setattr(assets, "security_reference", pin_price)
    monkeypatch.setattr(assets, "status_reference", pin_status)
    snapshot = build_framework_snapshot(service, draft)
    assert len(prices) == 1
    assert len(statuses) == 2  # Current manual permission and pinned historical status.
    first, second = [e.asset_inputs[0].reference for _, e in snapshot.unified_inputs]
    assert first == second


def test_automatic_snapshot_repins_discovered_price_endpoint(service, monkeypatch):
    draft, _ = bundle(service)
    draft = draft.model_copy(update={"end": None})
    assets = service.contexts._unified_assets
    original = assets.read_security

    def short_history(ref):
        frame = original(ref)
        return frame.loc[frame.session_date < frame.session_date.max()].copy()

    monkeypatch.setattr(assets, "read_security", short_history)
    compiled = service.compile_unified(draft, actor="short")
    plan = service.plans[compiled.compiled_id]
    expected = assets.sessions[-2]
    assert compiled.end == expected
    for ctx in (
        plan.resolved.investment,
        *(s.context for b in plan.resolved.branches for s in b.sources),
    ):
        assert ctx.unified_investment.qualification.sessions[-1] == expected
        assert all(r.as_of == expected for r in ctx.unified_valuation)


def test_automatic_history_scope_never_drops_unknown_catalog_identity(service, monkeypatch):
    from style_rotation.data.membership_history import MemberInterval, MembershipReference
    from style_rotation.experiment.framework_snapshot import build_framework_snapshot

    draft, _ = bundle(service)
    pool = service.pools.pool
    service.pools.pool = replace(pool, membership_mode="historical_membership")
    chosen = draft.selection.investment.selection.model_copy(
        update={"mode": "all_pool", "subject_keys": ()}
    )
    draft = draft.model_copy(
        update={
            "selection": draft.selection.model_copy(
                update={
                    "investment": draft.selection.investment.model_copy(
                        update={"selection": chosen}
                    )
                }
            )
        }
    )
    assets = service.contexts._unified_assets
    reference = MembershipReference(
        pool.universe_definition_id,
        UUID(int=555),
        "c" * 64,
        assets.sessions[0],
        assets.sessions[-1],
        datetime(2026, 9, 3, tzinfo=UTC),
        tuple(
            MemberInterval(sid, assets.sessions[0])
            for sid in (*sorted(pool.available_security_sids, key=str), UUID(int=999))
        ),
    )
    monkeypatch.setattr(assets, "membership_reference", lambda _: reference, raising=False)

    def no_prices(*args, **kwargs):
        pytest.fail("unsupported catalog scope should be reported before loading prices")

    monkeypatch.setattr(assets, "security_reference", no_prices)
    with pytest.raises(ValueError, match="unified_asset_metadata_incomplete"):
        build_framework_snapshot(service, draft)


def test_automatic_inputs_do_not_infer_tradability_from_price_presence(service, monkeypatch):
    from style_rotation.experiment.framework_snapshot import build_framework_snapshot

    draft, _ = bundle(service)

    def missing(sid):
        raise LookupError("asset_status_head_missing")

    monkeypatch.setattr(service.contexts._unified_assets, "status_reference", missing)
    with pytest.raises(ValueError, match="manual_investment_not_currently_selectable"):
        build_framework_snapshot(service, draft)


def test_snapshot_catalog_cannot_be_relabelled_to_another_source(service):
    from style_rotation.experiment.framework_snapshot import build_framework_snapshot

    draft, _ = bundle(service)
    snapshot = build_framework_snapshot(service, draft)
    key, item = snapshot.catalogs[0]
    changed = replace(
        snapshot,
        catalogs=(
            (key, replace(item, activation_channel="undeclared")),
            *snapshot.catalogs[1:],
        ),
    )
    with pytest.raises(ValueError, match="snapshot_catalog_source_differs"):
        service.compile(draft, actor="catalog", input_snapshot=changed)


def test_unified_asset_chart_ignores_legacy_price_envelope(service):
    from style_rotation.api.asset_market import read_asset_market

    draft, _ = bundle(service)
    assets = service.contexts._unified_assets
    sid = service.pools.pool.asset_states[0].security_sid
    view = read_asset_market(
        service.pools,
        service.data_root,
        draft.selection.investment.activation_channel,
        sid,
        assets=assets,
        known_at=datetime(2026, 10, 1, tzinfo=UTC),
    )
    assert view.revision_id == UUID(int=100)
    assert view.input_fingerprint
    assert view.bars[-1].session_date == assets.sessions[-1]


def test_unified_window_not_truncated_by_legacy_envelope(service):
    from style_rotation.experiment.framework_snapshot import build_framework_snapshot

    draft, _ = bundle(service)
    draft = draft.model_copy(update={"start": None, "end": None})
    known = datetime(2026, 10, 1, tzinfo=UTC)
    baseline = build_framework_snapshot(service, draft, known_at=known)
    service.pools.pool = replace(
        service.pools.pool,
        coverage_start=baseline.unified_inputs[0][1].qualification.sessions[2],
        coverage_end=baseline.unified_inputs[0][1].qualification.sessions[-2],
    )
    actual = build_framework_snapshot(service, draft, known_at=known)
    assert actual.unified_inputs == baseline.unified_inputs
    compiled = service.compile_unified(draft, actor="narrow-legacy")
    assert compiled.end == baseline.unified_inputs[0][1].qualification.sessions[-1]


def test_unknown_held_status_preserves_research_but_blocks_promotion():
    from types import SimpleNamespace

    from style_rotation.experiment.framework_runtime import FrameworkExperimentResult

    path = SimpleNamespace(daily_path=pd.DataFrame({"unknown_status_held_sids": [None, "asset"]}))
    result = FrameworkExperimentResult("x", {}, (), (path,), {}, (), "context")
    assert not result.promotion_allowed
    path.daily_path["unknown_status_held_sids"] = [None, ""]
    assert result.promotion_allowed


def test_product_maintenance_stops_orders_without_truncating_valuation(service):
    draft, _ = bundle(service)
    compiled = service.compile_unified(draft, actor="maintenance")
    plan = service.plans[compiled.compiled_id]
    stop = plan.resolved.investment.window.first_execution_session
    plan.maintenance_stop_before = stop
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()),
        actor="maintenance",
    )
    service.lane.submit(lambda: None).result(timeout=30)
    assert service.get(task.task_id, actor="maintenance").status == "completed"
    result = service.scheduler.get(task.task_id).result
    assert all(not target.plan.decisions for target in result.targets)
    assert all(
        pd.Timestamp(path.daily_path.session_date.max()).date() == compiled.end
        for path in result.backtests
    )
