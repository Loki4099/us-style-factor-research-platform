from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from style_rotation.data.asset_availability import AssetStatusInterval, AssetStatusReference
from style_rotation.data.membership_history import MemberInterval, MembershipReference
from style_rotation.data.security_history import SecurityHistoryReference
from style_rotation.data.unified import AssetDataReference
from style_rotation.experiment.framework_session import (
    FrameworkDraft,
    FrameworkSessionService,
    FrameworkSubmit,
)
from style_rotation.signal.materialization import SignalMaterializationService
from tests.unit import test_v026_factor_data as fixtures
from tests.unit.test_v026_factor_execution import selection

system = fixtures.system


class Assets:
    def __init__(self, setup):
        _, self.boundary, self.frames, _, self.sessions, _ = setup
        # Global asset identities cannot reuse an equity SID for the ETF preset.
        from dataclasses import replace

        import pandas as pd

        channel = "research_etf_fixture"
        etf = self.boundary.pools[channel]
        old = etf.asset_states[0]
        sid, listing = UUID(int=900001), UUID(int=900002)
        self.boundary.pools[channel] = replace(
            etf, asset_states=(replace(old, security_sid=sid, listing_sid=listing),)
        )
        for role, frame in self.frames.items():
            if "security_sid" in frame:
                copy = frame.loc[frame.security_sid.astype(str) == str(old.security_sid)].copy()
                copy["security_sid"] = str(sid)
                if "listing_sid" in copy:
                    copy["listing_sid"] = str(listing)
                self.frames[role] = pd.concat([frame, copy], ignore_index=True)
        self.pool = next(iter(self.boundary.pools.values()))
        self.known = self.pool.knowledge_cutoff_at

    def asset_identities(self, security_sids):
        from style_rotation.data.asset_selection import AssetIdentity, ListingIdentity

        states = {
            s.security_sid: s
            for s in tuple(s for p in self.boundary.pools.values() for s in p.asset_states)
        }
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

    def _candidate(self):
        pass

    def membership_reference(self, universe):
        return MembershipReference(
            universe,
            UUID(int=700),
            "c" * 64,
            self.sessions[0].date(),
            self.sessions[-1].date(),
            self.known,
            tuple(
                MemberInterval(sid, self.sessions[0].date())
                for sid in sorted(self.pool.available_security_sids, key=str)
            ),
        )

    def status_reference(self, sid):
        return AssetStatusReference(
            sid,
            "test",
            UUID(int=701),
            "d" * 64,
            self.known,
            (
                AssetStatusInterval(
                    self.sessions[0].date(),
                    self.sessions[-1].date() + timedelta(days=1),
                    True,
                    True,
                    True,
                    False,
                    None,
                    (),
                ),
            ),
        )

    def security_reference(self, sid, *, as_of, known_at):
        state = next(
            s for p in self.boundary.pools.values() for s in p.asset_states if s.security_sid == sid
        )
        part = AssetDataReference(
            sid, state.listing_sid, "market_daily_bar", UUID(int=702), "e" * 64, self.known
        )
        return SecurityHistoryReference(sid, as_of, known_at, (part,), ())

    def read_security(self, reference):
        frame = self.frames["valuation_market"]
        return (
            frame.loc[frame.security_sid.astype(str) == str(reference.security_sid)]
            .copy()
            .assign(close_as_traded=lambda f: f.close_adj)
        )


@pytest.mark.parametrize("narrow_legacy", [False, True])
@pytest.mark.parametrize("late_benchmark", [False, True])
@pytest.mark.parametrize("fixed_preset", [False, True])
def test_owned_unified_compile_materializes_asset_and_external_factor_and_completes(
    system, tmp_path, monkeypatch, fixed_preset, late_benchmark, narrow_legacy
):
    data, boundary, frames, _, sessions, _ = system
    data._contexts._unified_assets = Assets(system)
    for role in ("valuation_market", "benchmark_market"):
        frames[role]["open_adj"] = frames[role].close_adj
    if late_benchmark:
        from dataclasses import replace

        for key, pool in tuple(boundary.pools.items()):
            boundary.pools[key] = replace(
                pool,
                bindings=tuple(
                    replace(b, coverage_start=sessions[300].date())
                    if b.dataset_role == "benchmark_market"
                    else b
                    for b in pool.bindings
                ),
            )
    if narrow_legacy:
        from dataclasses import replace

        for key, pool in tuple(boundary.pools.items()):
            boundary.pools[key] = replace(
                pool,
                coverage_start=sessions[1].date(),
                coverage_end=sessions[-2].date(),
                bindings=tuple(
                    replace(b, coverage_start=sessions[1].date(), coverage_end=sessions[-2].date())
                    if b.dataset_role == "valuation_market"
                    else b
                    for b in pool.bindings
                ),
            )
    load = boundary.load_dataset

    def compatible(pool, **kwargs):
        kwargs["start"] = kwargs.get("start") or pool.coverage_start
        kwargs["end"] = kwargs.get("end") or pool.coverage_end
        binding = pool.binding(kwargs["role"])
        assert kwargs["start"] >= binding.coverage_start
        assert kwargs["end"] <= binding.coverage_end
        return load(pool, **kwargs)

    monkeypatch.setattr(boundary, "load_dataset", compatible)
    with ThreadPoolExecutor(max_workers=1) as lane:
        service = FrameworkSessionService(
            boundary,
            data._contexts,
            data._factors,
            SignalMaterializationService(cache_root=tmp_path / "signals"),
            data_root=tmp_path,
            execution_lane=lane,
        )
        chosen = selection(system)
        if fixed_preset:
            document = chosen.model_dump(mode="json")
            for branch in document["branches"]:
                for factor in branch["signals"]["factors"]:
                    if factor["signal_key"] == "market":
                        factor["factor_id"] = "market.spy.realized_volatility.w60"
            chosen = type(chosen).model_validate(document)
        draft = FrameworkDraft(
            selection=chosen, start=sessions[1265].date(), end=sessions[-1].date()
        )
        compiled = service.compile_unified(draft, actor="owned")
        plan = service.plans[compiled.compiled_id]
        assert plan.resolved.investment.unified_investment is not None
        assert plan.resolved.investment.unified_catalog
        assert all(c.unified_catalog for c in plan.owned_contexts)
        assert plan.owned_contexts and all(
            c.unified_investment is not None for c in plan.owned_contexts
        )
        if fixed_preset:
            assert any(
                c.activation_channel == "research_etf_fixture"
                and len(c.available_security_sids) == 1
                for c in plan.owned_contexts
            )
        else:
            assert any(
                "equal_weight_benchmark" in c.history_dataset_roles for c in plan.owned_contexts
            )
        assert all(c.profile == "research_backtest" for c in plan.owned_contexts)
        task = service.submit(
            FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="owned"
        )
        lane.submit(lambda: None).result(timeout=30)
        assert service.get(task.task_id, actor="owned").status == "completed"
        assert service.result(task.task_id, actor="owned").paths


def test_frozen_factor_reader_rejects_undeclared_assets_and_conflicting_revisions():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from style_rotation.data.asset_availability import AssetAvailabilityReference
    from style_rotation.experiment.framework_snapshot import FrozenSnapshotAssets

    sid = UUID(int=1)
    ref = AssetAvailabilityReference(sid, None, None)

    def evidence(reference):
        return SimpleNamespace(
            qualification=SimpleNamespace(
                selection=SimpleNamespace(membership_reference=None), sessions=()
            ),
            asset_inputs=(SimpleNamespace(reference=reference),),
        )

    snapshot = SimpleNamespace(catalogs=(), unified_inputs=(("investment", evidence(ref)),))
    reader = FrozenSnapshotAssets(None, snapshot)
    with pytest.raises(ValueError, match="asset_not_declared"):
        reader.status_reference(UUID(int=2))
    with pytest.raises(LookupError, match="asset_status_head_missing"):
        reader.status_reference(sid)
    changed = AssetAvailabilityReference(
        sid,
        None,
        AssetStatusReference(
            sid, "test", UUID(int=3), "f" * 64, datetime(2026, 1, 1, tzinfo=UTC), ()
        ),
    )
    snapshot.unified_inputs += (("source", evidence(changed)),)
    with pytest.raises(ValueError, match="asset_revisions_conflict"):
        FrozenSnapshotAssets(None, snapshot)


def test_unified_factor_plan_rejects_pool_versions_outside_snapshot(system, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from style_rotation.experiment.factor_session import window_projection
    from style_rotation.experiment.framework_snapshot import build_framework_snapshot

    data, boundary, _, _, sessions, _ = system
    data._contexts._unified_assets = Assets(system)
    load = boundary.load_dataset

    def compatible(pool, **kwargs):
        kwargs["start"] = kwargs.get("start") or pool.coverage_start
        kwargs["end"] = kwargs.get("end") or pool.coverage_end
        return load(pool, **kwargs)

    monkeypatch.setattr(boundary, "load_dataset", compatible)
    compiler = SimpleNamespace(pools=boundary, contexts=data._contexts, data_root=tmp_path)
    projection = window_projection(compiler, selection(system))
    snapshot = build_framework_snapshot(
        compiler,
        FrameworkDraft(selection=projection, start=sessions[1265].date(), end=sessions[-1].date()),
    )
    with pytest.raises(ValueError, match="unified_pool_versions_differ"):
        data.resolve(
            ("core.total_return.w5",),
            investment=projection.investment,
            start=sessions[0].date(),
            end=sessions[-1].date(),
            pinned_pools={},
            unified_snapshot=snapshot,
        )


def test_automatic_owned_compile_ignores_empty_legacy_historical_directory(
    system, tmp_path, monkeypatch
):
    from dataclasses import replace

    from tests.unit.test_v030_dependency_window import compiler

    with compiler(system, tmp_path, monkeypatch) as service:
        assets = service.contexts._unified_assets
        pool = assets.pool
        sids = pool.available_security_sids
        identities = {i.security_sid: i for i in assets.asset_identities(sids)}
        references = {
            sid: assets.security_reference(sid, as_of=pool.coverage_end, known_at=assets.known)
            for sid in sids
        }
        reads = []

        def directory(selected):
            reads.extend(selected)
            return tuple(identities[sid] for sid in sorted(selected, key=str))

        monkeypatch.setattr(assets, "asset_identities", directory)
        monkeypatch.setattr(
            assets,
            "security_reference",
            lambda sid, *, as_of, known_at: replace(
                references[sid], as_of=as_of, knowledge_cutoff=known_at
            ),
        )
        service.pools.pools[pool.activation_channel] = replace(pool, asset_states=())
        chosen = selection(system)
        draft = FrameworkDraft(
            selection=chosen, start=system[4][1265].date(), end=pool.coverage_end
        )
        compiled = service.compile_unified(draft, actor="catalog")
        plan = service.plans[compiled.compiled_id]
        assert set(plan.resolved.investment.available_security_sids) == set(sids)
        assert plan.resolved.investment.unified_catalog
        assert all(c.unified_catalog for c in plan.owned_contexts)
        assert len(reads) == len(set(reads)) == len(sids)
        task = service.submit(
            FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()),
            actor="catalog",
        )
        service.lane.submit(lambda: None).result(timeout=30)
        assert service.get(task.task_id, actor="catalog").status == "completed"
