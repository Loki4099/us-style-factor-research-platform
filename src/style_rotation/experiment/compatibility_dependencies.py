"""Roles still consumed through the compatibility reader, not release identity."""

from dataclasses import asdict

from style_rotation.data.universe_identity import DATED_MEMBERSHIP_MODES


def compatibility_dependencies(pool, *, securities=None, roles=None):
    historical = pool.membership_mode in DATED_MEMBERSHIP_MODES
    return {
        "schema": (
            "migratory_bird.compatibility_dependencies.v1"
            if roles is None
            else "migratory_bird.compatibility_dependencies.v2"
        ),
        # Model availability still uses this cutoff as a fallback.
        "knowledge_cutoff_at": pool.knowledge_cutoff_at
        if roles is None
        else dependency_cutoff(pool, roles),
        "profile": pool.profile,
        "channel": pool.activation_channel,
        "universe": (pool.universe_definition_id, pool.universe_key, pool.membership_mode),
        "bindings": tuple(
            {k: v for k, v in asdict(b).items() if k != "knowledge_cutoff_at"}
            for b in pool.bindings
            if b.dataset_role != "valuation_market" and (roles is None or b.dataset_role in roles)
        ),
        # The legacy calendar reader still selects these keys.
        "calendar_keys": tuple(sorted({s.calendar_key for s in pool.asset_states})),
        # Nonhistorical source selection still consumes the old directory.
        "directory": ()
        if historical
        else tuple(sorted({(str(s.security_sid), s.security_key) for s in pool.asset_states})),
        "lifecycle": tuple(
            asdict(e)
            for e in pool.lifecycle_events
            if securities is None or str(e.security_sid) in securities
        ),
    }


def dependency_cutoff(pool, roles):
    bindings = [pool.binding(r) for r in sorted(set(roles) - {"valuation_market"})]
    # Frozen adapters without per-revision metadata retain conservative legacy gating.
    # The real AssetPoolService always loads the revision-specific cutoffs.
    return max(
        (b.knowledge_cutoff_at or pool.knowledge_cutoff_at for b in bindings),
        default=pool.knowledge_cutoff_at,
    )


def selection_dependency_roles(selection):
    """Use the same expanded factor definitions as the actual input compiler."""
    from style_rotation.factor.library_catalog import load_factor_registry
    from style_rotation.factor.series import factor_dependency_roles

    registry = load_factor_registry()
    definitions = {d.definition_id: d for d in registry.definitions}
    roles = {selection.investment.activation_channel: {"calendar", "benchmark_market"}}
    for branch in selection.branches:
        for source in branch.signals.sources:
            required = roles.setdefault(source.activation_channel, {"calendar", "benchmark_market"})
            for factor in branch.signals.factors:
                if factor.source_key == source.source_key:
                    required.update(
                        factor_dependency_roles(registry, definitions[factor.definition_id])
                    )
    return roles
