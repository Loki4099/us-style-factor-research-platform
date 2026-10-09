"""Permanent invalidation follows dated lifecycle evidence, never price absence."""

from sqlalchemy import text


def record_invalidations(engine):
    if engine is None or engine.url.database != "style_rotation_v030_candidate":
        return 0
    with engine.begin() as c:
        result = c.execute(
            text("""
INSERT INTO product.version_invalidation(product_version_id,lifecycle_event_id,reason_code)
SELECT m.product_version_id,e.lifecycle_event_id,'manual_member_terminal_lifecycle'
FROM product.investment_scope s JOIN product.investment_member m USING(product_version_id)
JOIN catalog.security_lifecycle_event e ON e.security_sid=m.security_sid
WHERE s.scope_kind='manual_members' AND e.known_at<=now()
 AND e.event_type IN ('cash_merger','stock_merger','delisting','liquidation')
 AND e.last_trading_session IS NOT NULL AND e.last_trading_session<CURRENT_DATE
 AND e.effective_session<=CURRENT_DATE
ON CONFLICT DO NOTHING
""")
        )
        return result.rowcount


def invalidation_reasons(engine, version, *, connection=None):
    if engine is None or engine.url.database != "style_rotation_v030_candidate":
        return ()
    from contextlib import nullcontext

    with nullcontext(connection) if connection is not None else engine.connect() as c:
        return tuple(
            c.execute(
                text(
                    "SELECT DISTINCT reason_code FROM product.version_invalidation "
                    "WHERE product_version_id=:v ORDER BY reason_code"
                ),
                dict(v=version),
            ).scalars()
        )


def require_valid_product(engine, version, *, connection=None):
    if invalidation_reasons(engine, version, connection=connection):
        raise ValueError("product_version_invalidated_by_confirmed_terminal_member")


def compile_product_maintenance(sessions, engine, binding, draft, *, actor):
    """Retain durable selections; only new manual input needs current status."""
    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.data.investment_scope import ProductInvestmentScopes
    from style_rotation.data.manual_selection import DURABLE_MANUAL_SCOPE, DURABLE_TERMINAL_DATE

    scope = ProductInvestmentScopes(engine).validate(binding.product_version_id)
    with engine.connect() as c:
        cutoff = c.scalar(
            text(
                "SELECT min(e.effective_session) FROM product.version_invalidation i "
                "JOIN catalog.security_lifecycle_event e USING(lifecycle_event_id) "
                "WHERE i.product_version_id=:v"
            ),
            dict(v=binding.product_version_id),
        )
    token = DURABLE_MANUAL_SCOPE.set(frozenset(scope.security_sids))
    terminal_token = DURABLE_TERMINAL_DATE.set(cutoff)
    try:
        compiled = sessions.compile(draft, actor=actor)
    finally:
        DURABLE_TERMINAL_DATE.reset(terminal_token)
        DURABLE_MANUAL_SCOPE.reset(token)
    if cutoff is not None:
        with sessions.lock:
            plan = sessions._plan(compiled.compiled_id, actor)
            plan.maintenance_stop_before = cutoff
            compiled = compiled.model_copy(
                update={
                    "fingerprint": sha256_hexdigest(
                        dict(compiled=compiled.fingerprint, maintenance_stop_before=cutoff)
                    )
                }
            )
            plan.compiled = compiled
    return compiled
