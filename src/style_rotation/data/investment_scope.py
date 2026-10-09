"""One investment selection contract for ephemeral experiments and durable products."""

from contextlib import nullcontext
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.unified import UnifiedAssetData


@dataclass(frozen=True)
class InvestmentScope:
    kind: str
    universe_id: UUID | None = None
    security_sids: tuple[UUID, ...] = ()

    def __post_init__(self):
        object.__setattr__(
            self,
            "security_sids",
            tuple(sorted((UUID(str(s)) for s in self.security_sids), key=str)),
        )
        if self.kind == "historical_pool":
            if self.universe_id is None or self.security_sids:
                raise ValueError("historical_pool_requires_universe_only")
        elif self.kind == "manual_members":
            if self.universe_id is not None or not self.security_sids:
                raise ValueError("manual_scope_requires_members_only")
            if len(set(self.security_sids)) != len(self.security_sids):
                raise ValueError("manual_scope_duplicate_identity")
        else:
            raise ValueError("unknown_investment_scope")

    @property
    def fingerprint(self):
        return sha256_hexdigest(
            dict(
                kind=self.kind,
                universe=self.universe_id,
                members=sorted(str(s) for s in self.security_sids),
            )
        )

    def timeline(self, assets: UnifiedAssetData, *, start, end, membership_reference=None):
        from datetime import timedelta

        from style_rotation.data.membership_history import InvestmentTimeline, MemberInterval

        if start > end:
            raise ValueError("investment_window_reversed")
        if self.kind == "manual_members":
            if membership_reference is not None:
                raise ValueError("manual_scope_has_no_pool_revision")
            # Fixed manual selections do not inherit any index's inclusion or
            # exit dates. Availability/tradability is a separate qualification.
            intervals = tuple(
                MemberInterval(sid, start, end + timedelta(days=1)) for sid in self.security_sids
            )
            return InvestmentTimeline(self.fingerprint, start, end, intervals)
        reference = membership_reference or assets.membership_reference(self.universe_id)
        if reference.universe_id != self.universe_id:
            raise ValueError("investment_membership_universe_mismatch")
        intervals = reference.timeline(start=start, end=end)
        return InvestmentTimeline(self.fingerprint, start, end, intervals, reference)

    def preparation_timeline(self, assets, *, start, end, membership_reference=None):
        """Price warmup may precede membership evidence; it grants no membership.

        Keep the requested price axis intact. Only membership eligibility is
        clipped to its evidenced range; the ordinary timeline remains strict.
        """
        from style_rotation.data.membership_history import InvestmentTimeline

        if self.kind == "manual_members":
            return self.timeline(assets, start=start, end=end)
        reference = membership_reference or assets.membership_reference(self.universe_id)
        if reference.universe_id != self.universe_id:
            raise ValueError("investment_membership_universe_mismatch")
        if start > end or end < reference.coverage_start:
            raise ValueError("investment_preparation_without_member_evidence")
        intervals = reference.timeline(start=max(start, reference.coverage_start), end=end)
        return InvestmentTimeline(self.fingerprint, start, end, intervals, reference)

    def members(self, assets: UnifiedAssetData, *, as_of, membership_revision_id=None):
        if self.kind == "manual_members":
            if membership_revision_id is not None:
                raise ValueError("manual_scope_has_no_pool_revision")
            return tuple(sorted(self.security_sids, key=str))
        value = assets.membership(self.universe_id, as_of=as_of, revision_id=membership_revision_id)
        return tuple(UUID(s) for s in value["security_sids"])


class ProductInvestmentScopes:
    def __init__(self, engine):
        self.engine = engine

    def save(self, product_version_id, scope, *, connection=None):
        if self.engine.url.database != "style_rotation_v030_candidate":
            raise ValueError("product_scope_write_requires_candidate")
        with nullcontext(connection) if connection is not None else self.engine.begin() as c:
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                dict(key=f"product-scope:{product_version_id}"),
            )
            prior = c.scalar(
                text(
                    "SELECT selection_fingerprint FROM product.investment_scope WHE"
                    "RE product_version_id=:id"
                ),
                dict(id=product_version_id),
            )
            if prior:
                if prior != scope.fingerprint:
                    raise ValueError("product_scope_immutable_create_new_version")
                return
            c.execute(
                text(
                    "INSERT INTO product.investment_scope (product_version_id,scope"
                    "_kind,universe_definition_id,selection_fingerprint) VALUES(:id"
                    ",:kind,:universe,:fingerprint)"
                ),
                dict(
                    id=product_version_id,
                    kind=scope.kind,
                    universe=scope.universe_id,
                    fingerprint=scope.fingerprint,
                ),
            )
            if scope.security_sids:
                c.execute(
                    text(
                        "INSERT INTO product.investment_member (product_version_id,secu"
                        "rity_sid) VALUES(:id,:sid)"
                    ),
                    [dict(id=product_version_id, sid=s) for s in scope.security_sids],
                )

    def load(self, product_version_id):
        with self.engine.connect() as c:
            row = (
                c.execute(
                    text("SELECT * FROM product.investment_scope WHERE product_version_id=:id"),
                    dict(id=product_version_id),
                )
                .mappings()
                .one()
            )
            members = tuple(
                c.execute(
                    text(
                        "SELECT security_sid FROM product.investment_member WHERE produ"
                        "ct_version_id=:id ORDER BY security_sid"
                    ),
                    dict(id=product_version_id),
                ).scalars()
            )
            scope = InvestmentScope(row["scope_kind"], row["universe_definition_id"], members)
            if scope.fingerprint != row["selection_fingerprint"]:
                raise ValueError("product_scope_content_changed")
            return scope

    def from_legacy(self, product_version_id, *, connection=None):
        """Extract, never reinterpret, the selection from immutable promotion evidence."""
        with nullcontext(connection) if connection is not None else self.engine.connect() as c:
            row = (
                c.execute(
                    text(
                        "SELECT resolved_configuration,research_asset_pool_revision_id "
                        "FROM product.product_version WHERE product_version_id=:id"
                    ),
                    dict(id=product_version_id),
                )
                .mappings()
                .one()
            )
            config = row["resolved_configuration"]
            research = config.get("research_framework_selection", {}).get("investment")
            production = config.get("framework_selection", {}).get("investment")
            if not research or not production:
                raise ValueError("legacy_product_has_no_framework_scope")
            if research["selection"] != production["selection"]:
                raise ValueError("legacy_research_production_selection_conflict")
            selection = research["selection"]
            if selection["mode"] == "all_pool":
                if selection["subject_keys"]:
                    raise ValueError("all_pool_cannot_include_manual_members")
                universe = c.scalar(
                    text(
                        "SELECT universe_definition_id FROM data.asset_pool_release WHE"
                        "RE asset_pool_revision_id=:id"
                    ),
                    dict(id=row["research_asset_pool_revision_id"]),
                )
                scope = InvestmentScope("historical_pool", universe)
            elif selection["mode"] == "subset":
                sids = []
                for key in selection["subject_keys"]:
                    sids.append(
                        c.execute(
                            text(
                                "SELECT security_sid FROM catalog.security WHERE security_key=:key"
                            ),
                            dict(key=key),
                        ).scalar_one()
                    )
                scope = InvestmentScope("manual_members", security_sids=tuple(sids))
            else:
                raise ValueError("unknown_legacy_selection_mode")
        return scope

    def adopt_legacy(self, product_version_id, *, connection=None):
        scope = self.from_legacy(product_version_id, connection=connection)
        self.save(product_version_id, scope, connection=connection)
        return scope

    def validate(self, product_version_id):
        scope = self.load(product_version_id)
        if scope != self.from_legacy(product_version_id):
            raise ValueError("product_scope_differs_from_frozen_configuration")
        return scope
