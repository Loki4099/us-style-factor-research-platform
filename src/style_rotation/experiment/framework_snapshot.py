"""Admit a complete pinned input bundle through the actual framework compiler."""

import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.data.manual_selection import DURABLE_TERMINAL_DATE
from style_rotation.data.universe_identity import DATED_MEMBERSHIP_MODES, membership_universe
from style_rotation.experiment.catalog_scope import catalog_runtime_metadata, catalog_sessions
from style_rotation.experiment.compilation import _model_readiness_sessions, _pool_sessions
from style_rotation.experiment.framework_inputs import _subjects
from style_rotation.experiment.market_environment import resolve_market_execution_environment
from style_rotation.experiment.unified_eligibility import qualify_investment
from style_rotation.experiment.window import resolve_unified_window
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.model.runtime import ModelRunRequest


def resolve_snapshot_window(service, draft, snapshot, *, profile):
    selection = draft.selection
    keys = (
        "investment",
        *(f"{b.framework}:{s.source_key}" for b in selection.branches for s in b.signals.sources),
    )
    snapshot.require_inputs(keys)
    channels = {
        selection.investment.activation_channel,
        *(s.activation_channel for b in selection.branches for s in b.signals.sources),
    }
    pools = {key: snapshot.pool(key, profile) for key in channels}
    from style_rotation.experiment.factor_session import dependency_coverage

    dependency_start, dependency_end = dependency_coverage(
        service, selection, profile=profile, snapshot=snapshot, unified=True
    )
    quality = current_research_method_registry().experiment_window_policy.quality_floor
    admitted = []

    def check(key, channel, chosen, history, model):
        evidence = snapshot.investment(key)
        if evidence is None:
            raise ValueError("snapshot_unified_input_scope_differs")
        q = evidence.qualification
        if q.sessions[0] < dependency_start or q.sessions[-1] > dependency_end:
            raise ValueError("snapshot_outside_declared_dependency_coverage")
        pool = pools[channel]
        catalog = snapshot.catalog(key)
        _, sids = _subjects(pool, chosen, catalog)
        if set(sids) != set(q.selection.security_sids):
            raise ValueError("unified_catalog_selection_scope_differs")
        if catalog is not None:
            item = dict(snapshot.catalogs)[key]
            if item.activation_channel != channel or item.selection != chosen:
                raise ValueError("snapshot_catalog_source_differs")
            if catalog.timeline != q.selection:
                raise ValueError("snapshot_catalog_timeline_differs")
            calendar = catalog_sessions(
                service.pools,
                pool,
                catalog,
                data_root=service.data_root,
                start=q.sessions[0],
                end=q.sessions[-1],
            )
        else:
            calendar = _pool_sessions(
                service.pools,
                pool,
                data_root=service.data_root,
                visible=frozenset(sids),
                coverage_start=q.sessions[0],
                coverage_end=q.sessions[-1],
            )
        if calendar != q.sessions:
            raise ValueError("snapshot_calendar_evidence_differs")
        membership = q.selection.membership_reference
        historical = chosen.mode == "all_pool" and pool.membership_mode in DATED_MEMBERSHIP_MODES
        if historical:
            if membership is None or membership.universe_id != (
                membership_universe(service.contexts._unified_assets, pool)
                if catalog is not None
                else pool.universe_definition_id
            ):
                raise ValueError("snapshot_membership_universe_differs")
        elif membership is not None:
            raise ValueError("snapshot_fixed_selection_has_historical_membership")
        expected = qualify_investment(
            q.selection,
            tuple(i.availability for i in evidence.asset_inputs),
            sessions=q.sessions,
            factor_history_sessions=history,
            model_readiness_sessions=model,
            minimum_strategy_population=1,
            minimum_factor_coverage_ratio=float(quality.minimum_factor_coverage_ratio),
            minimum_member_coverage_ratio=float(
                quality.historical_membership_population_floor_ratio
            )
            if historical and pool.membership_mode != "fixed_research_selection"
            else 0.0,
        )
        if expected != q:
            raise ValueError("snapshot_qualification_contract_mismatch")
        admitted.append(evidence)

    for requirement in framework_requirements(selection):
        check(*requirement)
    pool = pools[selection.investment.activation_channel]
    q = admitted[0].qualification
    catalog = snapshot.catalog("investment")
    scope = (
        catalog_runtime_metadata(catalog.identities, universe_key=pool.universe_key)[0]
        if catalog is not None
        else pool.runtime_scope(visible_security_sids=frozenset(q.selection.security_sids))
    )
    environment = resolve_market_execution_environment(scope)
    binding = pool.binding(environment.benchmark_dataset_role)
    benchmark_start = max(q.sessions[0], binding.coverage_start)
    benchmark_end = min(q.sessions[-1], binding.coverage_end)
    if benchmark_start > benchmark_end:
        raise ValueError("framework_benchmark_has_no_valid_prices")
    benchmark = service.pools.load_dataset(
        pool,
        role=environment.benchmark_dataset_role,
        data_root=service.data_root,
        start=benchmark_start,
        end=benchmark_end,
        enforce_asset_state=False,
        reference_security_key=environment.benchmark_subject_security_key,
    )
    prices = pd.to_numeric(benchmark.close_adj, errors="coerce")
    days = frozenset(
        pd.to_datetime(
            benchmark.loc[prices.gt(0) & prices.lt(float("inf")), "session_date"]
        ).dt.date
    )
    window, days = resolve_unified_window(
        tuple(admitted),
        benchmark_days=days,
        requested_start=draft.start,
        requested_end=draft.end,
        maintenance_stop_before=DURABLE_TERMINAL_DATE.get(),
    )
    return window, pools, days


def framework_requirements(selection):
    definitions = {d.definition_id: d for d in load_factor_registry().definitions}
    yield (
        "investment",
        selection.investment.activation_channel,
        selection.investment.selection,
        0,
        0,
    )
    for branch in selection.branches:
        model = (
            branch.rule.minimum_reference_observations
            if branch.framework == "timing"
            else _model_readiness_sessions(
                ModelRunRequest(
                    "framework-readiness",
                    branch.signals.model.family_key,
                    tuple(f.signal_key for f in branch.signals.factors),
                    target_key=branch.signals.model.target_key,
                    training_preset_key=branch.signals.model.training_preset_key,
                )
            )
        )
        for source in branch.signals.sources:
            history = max(
                definitions[f.definition_id].history.input_history_sessions
                for f in branch.signals.factors
                if f.source_key == source.source_key
            )
            yield (
                f"{branch.framework}:{source.source_key}",
                source.activation_channel,
                source.selection,
                history,
                model,
            )


class _PinnedAssetReader:
    """One request reuses each fixed reference, even across several branches."""

    def __init__(self, assets):
        self.assets = assets
        self.identities = {}
        self.statuses, self.prices = {}, {}
        self.availability = {}

    def asset_identities(self, sids):
        missing = set(sids) - self.identities.keys()
        if missing:
            values = self.assets.asset_identities(tuple(sorted(missing, key=str)))
            if {v.security_sid for v in values} != missing or len(values) != len(missing):
                raise ValueError("snapshot_catalog_identity_scope_differs")
            self.identities.update((v.security_sid, v) for v in values)
        return tuple(self.identities[sid] for sid in sorted(sids, key=str))

    def prepare_references(self, sids, *, as_of, known_at):
        status_batch = getattr(self.assets, "status_references", None)
        status_missing = tuple(s for s in sorted(set(sids), key=str) if s not in self.statuses)
        if status_missing and callable(status_batch):
            values = status_batch(status_missing)
            if set(values) != set(status_missing):
                raise ValueError("snapshot_status_reference_scope_differs")
            self.statuses.update(values)
        missing = tuple(s for s in sorted(set(sids), key=str) if (s, as_of) not in self.prices)
        batch = getattr(self.assets, "security_references", None)
        if missing and callable(batch):
            values = batch(missing, as_of=as_of, known_at=known_at)
            if set(values) != set(missing):
                raise ValueError("snapshot_price_reference_scope_differs")
            self.prices.update(((sid, as_of), value) for sid, value in values.items())

    def status_reference(self, sid):
        if sid not in self.statuses:
            try:
                self.statuses[sid] = self.assets.status_reference(sid)
            except LookupError as error:
                if error.args != ("asset_status_head_missing",):
                    raise
                self.statuses[sid] = None
        value = self.statuses[sid]
        if value is None:
            raise LookupError("asset_status_head_missing")
        return value

    def security_reference(self, sid, *, as_of, known_at):
        key = (sid, as_of)
        if key not in self.prices:
            try:
                self.prices[key] = self.assets.security_reference(
                    sid, as_of=as_of, known_at=known_at
                )
            except LookupError as error:
                if error.args != ("security_history_missing",):
                    raise
                self.prices[key] = None
        value = self.prices[key]
        if value is None:
            raise LookupError("security_history_missing")
        return value

    def read_security(self, reference):
        return self.assets.read_security(reference)

    def availability_read(self, reference, *, sessions):
        from style_rotation.data.asset_availability import read_availability

        key = (reference.fingerprint, sessions)
        if key not in self.availability:
            self.availability[key] = read_availability(self.assets, reference, sessions=sessions)
        return self.availability[key]

    def availability_many(self, references, *, sessions):
        references = tuple(references)
        missing = tuple(r for r in references if (r.fingerprint, sessions) not in self.availability)
        if missing:
            batch = getattr(self.assets, "availability_many", None)
            values = (
                batch(missing, sessions=sessions)
                if callable(batch)
                else tuple(self.availability_read(r, sessions=sessions) for r in missing)
            )
            if len(values) != len(missing) or any(
                value.reference != ref for ref, value in zip(missing, values, strict=True)
            ):
                raise ValueError("snapshot_availability_scope_differs")
            self.availability.update(
                ((ref.fingerprint, sessions), value)
                for ref, value in zip(missing, values, strict=True)
            )
        return tuple(self.availability[(r.fingerprint, sessions)] for r in references)


def build_framework_snapshot(
    service, draft, *, known_at=None, profile="research_backtest", with_window=False
):
    """Automatically assemble candidate evidence; no data acquisition or publication.

    Non-price bindings still use admitted pool envelopes until their migration.
    Unsupported historical identities are reported before any scope is reduced.
    """
    from datetime import UTC, datetime

    from style_rotation.catalog.factor_selection import FactorExperimentSelection
    from style_rotation.data.asset_selection import resolve_asset_selection
    from style_rotation.data.investment_scope import InvestmentScope
    from style_rotation.experiment.framework_inputs import (
        FrameworkCatalogInput,
        FrameworkInputSnapshot,
    )
    from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility

    if isinstance(draft.selection, FactorExperimentSelection):
        raise ValueError("factor_owned_snapshot_requires_dependency_adapter")
    assets = service.contexts._unified_assets
    if assets is None:
        raise ValueError("unified_asset_reader_not_configured")
    assets._candidate()
    known_at = known_at or datetime.now(UTC)
    if known_at.utcoffset() is None:
        raise ValueError("snapshot_unified_knowledge_cutoff_required")
    requirements = tuple(framework_requirements(draft.selection))
    pools = {
        channel: service.pools.resolve(profile=profile, activation_channel=channel)
        for channel in sorted({r[1] for r in requirements})
    }
    from style_rotation.experiment.factor_session import dependency_coverage

    dependency_start, dependency_end = dependency_coverage(
        service,
        draft.selection,
        profile=profile,
        snapshot=FrameworkInputSnapshot(tuple(pools.values())),
        unified=True,
    )
    start = max(dependency_start, *(p.binding("calendar").coverage_start for p in pools.values()))
    end = min(dependency_end, *(p.binding("calendar").coverage_end for p in pools.values()))
    if draft.end is not None:
        end = min(end, draft.end)
    references, scopes = {}, {}
    for key, channel, chosen, _, _ in requirements:
        pool = pools[channel]
        historical = chosen.mode == "all_pool" and pool.membership_mode in DATED_MEMBERSHIP_MODES
        if historical:
            universe = membership_universe(assets, pool)
            if universe not in references:
                references[universe] = assets.membership_reference(universe)
            ref = references[universe]
            start, end = max(start, ref.coverage_start), min(end, ref.coverage_end)
            scopes[key] = InvestmentScope("historical_pool", universe)
        else:
            from style_rotation.data.manual_selection import pool_asset_identities

            identities = (
                {
                    i.security_key: i.security_sid
                    for i in pool_asset_identities(assets, pool)
                    if i.security_key is not None
                }
                if key == "investment" and chosen.mode == "subset"
                else {s.security_key: s.security_sid for s in pool.asset_states}
            )
            requested = set(chosen.subject_keys) if chosen.mode == "subset" else set(identities)
            if not requested or not requested <= identities.keys():
                raise ValueError("selected_subject_unavailable_in_source")
            sids = tuple(sorted({identities[k] for k in requested}, key=str))
            if key == "investment" and chosen.mode == "subset":
                from style_rotation.data.manual_selection import (
                    DURABLE_MANUAL_SCOPE,
                    current_selection_day,
                    require_current_manual_investment,
                )

                if frozenset(sids) != DURABLE_MANUAL_SCOPE.get():
                    require_current_manual_investment(
                        assets, sids, current_selection_day(pool, now=known_at)
                    )
            scopes[key] = InvestmentScope("manual_members", security_sids=sids)
    quality = current_research_method_registry().experiment_window_policy.quality_floor
    reader = _PinnedAssetReader(assets)
    # Actual benchmark/price coverage can be shorter than the catalog envelope.
    # Re-pin at the discovered endpoint so execution references match the window.
    for _ in range(3):
        inputs, catalogs = [], []
        for key, channel, chosen, history, model in requirements:
            pool, scope = pools[channel], scopes[key]
            if start >= end:
                raise ValueError("framework_history_insufficient")
            ref = references.get(scope.universe_id)
            selected = resolve_asset_selection(
                reader, scope, start=start, end=end, membership_reference=ref
            )
            sessions = catalog_sessions(
                service.pools, pool, selected, data_root=service.data_root, start=start, end=end
            )
            # Align membership intervals to the exact admitted calendar without dropping identities.
            from dataclasses import replace

            timeline = scope.timeline(
                assets, start=sessions[0], end=sessions[-1], membership_reference=ref
            )
            if set(timeline.security_sids) != set(selected.timeline.security_sids):
                selected = resolve_asset_selection(
                    reader, scope, start=sessions[0], end=sessions[-1], membership_reference=ref
                )
            else:
                selected = replace(selected, timeline=timeline)
            catalogs.append((key, FrameworkCatalogInput(channel, chosen, selected)))
            evidence = resolve_investment_eligibility(
                reader,
                timeline,
                known_at=known_at,
                sessions=sessions,
                factor_history_sessions=history,
                model_readiness_sessions=model,
                minimum_strategy_population=1,
                minimum_factor_coverage_ratio=float(quality.minimum_factor_coverage_ratio),
                minimum_member_coverage_ratio=float(
                    quality.historical_membership_population_floor_ratio
                )
                if ref is not None and pool.membership_mode != "fixed_research_selection"
                else 0.0,
            )
            inputs.append((key, evidence))
        snapshot = FrameworkInputSnapshot(
            tuple(pools.values()), tuple(inputs), known_at, tuple(catalogs)
        )
        resolved_window = resolve_snapshot_window(service, draft, snapshot, profile=profile)
        window = resolved_window[0]
        if all(i.qualification.sessions[-1] == window.result_end_session for _, i in inputs):
            return (snapshot, resolved_window) if with_window else snapshot
        end = window.result_end_session
    raise ValueError("snapshot_coverage_did_not_stabilize")


class FrozenSnapshotAssets:
    """Read a compiler's admitted asset references without re-resolving heads."""

    def __init__(self, assets, snapshot):
        self.assets, self.snapshot = assets, snapshot
        self.identities = {}
        for _, item in snapshot.catalogs:
            for identity in item.assets.identities:
                previous = self.identities.setdefault(identity.security_sid, identity)
                if previous != identity:
                    raise ValueError("snapshot_catalog_revisions_conflict")
        self.references, self.memberships = {}, {}
        self._availability = {}
        for _, evidence in snapshot.unified_inputs:
            membership = evidence.qualification.selection.membership_reference
            if membership is not None:
                previous = self.memberships.setdefault(membership.universe_id, membership)
                if previous != membership:
                    raise ValueError("snapshot_membership_revisions_conflict")
            for item in evidence.asset_inputs:
                ref = item.reference
                self._availability.setdefault(ref.fingerprint, []).append(
                    (frozenset(evidence.qualification.sessions), item)
                )
                previous = self.references.setdefault(ref.security_sid, ref)
                if previous != ref:
                    raise ValueError("snapshot_asset_revisions_conflict")

    def asset_identities(self, sids):
        if not set(sids) <= self.identities.keys():
            raise ValueError("snapshot_factor_catalog_not_declared")
        return tuple(self.identities[sid] for sid in sorted(sids, key=str))

    def security_reference(self, sid, *, as_of, known_at):
        reference = self.references.get(sid)
        if reference is None:
            raise ValueError("snapshot_factor_asset_not_declared")
        if reference.price is None:
            raise LookupError("security_history_missing")
        if reference.price.as_of < as_of or reference.price.knowledge_cutoff > known_at:
            raise ValueError("snapshot_factor_price_window_differs")
        from dataclasses import replace

        return replace(reference.price, as_of=as_of)

    def status_reference(self, sid):
        reference = self.references.get(sid)
        if reference is None:
            raise ValueError("snapshot_factor_asset_not_declared")
        if reference.status is None:
            raise LookupError("asset_status_head_missing")
        return reference.status

    def membership_reference(self, universe):
        if universe not in self.memberships:
            raise ValueError("snapshot_factor_membership_not_declared")
        return self.memberships[universe]

    def read_security(self, reference):
        return self.assets.read_security(reference)

    def availability_many(self, references, *, sessions):
        from style_rotation.data.asset_availability import slice_availability

        if not sessions or sessions != tuple(sorted(set(sessions))):
            raise ValueError("asset_availability_sessions_not_canonical")
        requested = frozenset(sessions)
        results = []
        from dataclasses import replace

        for reference in references:
            original = self.references.get(reference.security_sid)
            comparable = reference
            if original is not None and reference.price is not None and original.price is not None:
                if reference.price.as_of > original.price.as_of:
                    raise ValueError("snapshot_factor_price_window_differs")
                comparable = replace(
                    reference, price=replace(reference.price, as_of=original.price.as_of)
                )
            if original != comparable:
                raise ValueError("snapshot_factor_asset_not_declared")
            matches = self._availability.get(original.fingerprint, ())
            matched = next(((days, item) for days, item in matches if requested <= days), None)
            if matched is None:
                raise ValueError("snapshot_factor_availability_window_differs")
            # Request-owned admission evidence is immutable; no new head lookup or I/O.
            # New submissions still run the normal source-current guards.
            days, match = matched
            sliced = match if requested == days else slice_availability(match, sessions=sessions)
            results.append(
                replace(
                    sliced,
                    reference=reference,
                    availability=replace(
                        sliced.availability, source_fingerprint=reference.fingerprint
                    ),
                )
            )
        return tuple(results)

    def availability_read(self, reference, *, sessions):
        return self.availability_many((reference,), sessions=sessions)[0]
