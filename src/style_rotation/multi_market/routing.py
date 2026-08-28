from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_validator

from style_rotation.multi_market.contracts import (
    MarketKey,
    MarketPlane,
    MarketProfile,
    PublicationRef,
    StrictContract,
)


class RouterTarget(StrictContract):
    """Deployment locator. It is deliberately absent from business identity."""

    schema_version: Literal["v0.23.market_router_target.v1.1"] = "v0.23.market_router_target.v1.1"
    market_key: MarketKey
    database_profile_key: Literal["us_active", "cn_landing"]
    database_name: str = Field(min_length=1)
    access_mode: Literal["read_only"] = "read_only"
    principal_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]+$")
    allowed_planes: frozenset[MarketPlane] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_permissions(self) -> RouterTarget:
        if self.market_key == "CN":
            if (
                self.database_profile_key != "cn_landing"
                or self.database_name != "style_rotation_cn_etf_jobsearch"
                or self.allowed_planes != frozenset({"research"})
            ):
                raise ValueError("WP0 CN RouterTarget must be explicit and Research-only")
        elif self.database_profile_key != "us_active":
            raise ValueError("US RouterTarget must use us_active")
        return self


@dataclass(frozen=True, slots=True)
class PublicationBinding:
    reference: PublicationRef
    database_profile_key: str
    plane: MarketPlane
    local_artifact_id: uuid.UUID
    publication_status: str


@dataclass(frozen=True, slots=True)
class ResolvedPublication:
    reference: PublicationRef
    target: RouterTarget
    plane: MarketPlane
    local_artifact_id: uuid.UUID


class MarketRouter:
    """Pure fail-closed interface skeleton; no Engine, DSN, SQL, ACL or network."""

    def __init__(
        self, *, profiles: Iterable[MarketProfile], targets: Iterable[RouterTarget]
    ) -> None:
        self._profiles = _unique_by_market(tuple(profiles), label="MarketProfile")
        self._targets = _unique_by_market(tuple(targets), label="RouterTarget")
        if self._profiles.keys() != self._targets.keys():
            raise ValueError("Every market requires one explicit Profile and RouterTarget")

    def route(self, *, market_key: str | None, plane: str) -> RouterTarget:
        if market_key is None:
            raise ValueError("market_key is required; default-US fallback is forbidden")
        if market_key not in self._targets:
            raise LookupError(f"Unknown market_key: {market_key}")
        typed_plane = _validated_plane(plane)
        target = self._targets[market_key]
        if typed_plane not in target.allowed_planes:
            raise PermissionError(f"{market_key} target does not permit the {plane} plane")
        return target


class PublicationResolver:
    """Pure exact-ref lookup skeleton; object availability and ACL belong to WP2."""

    def __init__(self, router: MarketRouter, *, bindings: Iterable[PublicationBinding]) -> None:
        self._router = router
        self._bindings: dict[tuple[str, MarketPlane], PublicationBinding] = {}
        coordinate_integrity: dict[str, str] = {}
        for binding in bindings:
            coordinate = binding.reference.coordinate.fingerprint
            exact_ref = binding.reference.fingerprint
            prior = coordinate_integrity.get(coordinate)
            if prior is not None and prior != exact_ref:
                raise ValueError("Publication coordinate integrity conflict")
            coordinate_integrity[coordinate] = exact_ref
            key = (coordinate, binding.plane)
            if key in self._bindings:
                raise ValueError("Duplicate Publication binding for coordinate and plane")
            self._bindings[key] = binding

    def resolve(
        self, reference: PublicationRef, *, market_key: str | None, plane: str
    ) -> ResolvedPublication:
        if market_key != reference.market_key:
            raise ValueError("PublicationRef market does not match requested market")
        target = self._router.route(market_key=market_key, plane=plane)
        typed_plane = _validated_plane(plane)
        binding = self._bindings.get((reference.coordinate.fingerprint, typed_plane))
        if binding is None:
            raise LookupError("Unknown PublicationCoordinate for requested market plane")
        if binding.reference != reference:
            raise ValueError("PublicationRef integrity does not match bound coordinate")
        if binding.database_profile_key != target.database_profile_key:
            raise ValueError("Publication binding is routed to wrong database profile")
        if binding.reference.market_key != target.market_key:
            raise ValueError("Publication binding crossed a market boundary")
        if binding.publication_status != "published":
            raise ValueError("PublicationRef does not resolve to published binding")
        return ResolvedPublication(reference, target, typed_plane, binding.local_artifact_id)


def build_wp0_router(*, us_database_name: str) -> MarketRouter:
    from style_rotation.multi_market.bundle import cn_market_profile, us_market_profile

    if not us_database_name.strip():
        raise ValueError("US active database name must be explicit")
    return MarketRouter(
        profiles=(us_market_profile(), cn_market_profile()),
        targets=(
            RouterTarget(
                market_key="US",
                database_profile_key="us_active",
                database_name=us_database_name,
                principal_key="us_active_reader",
                allowed_planes=frozenset({"research", "product", "active_channel", "export"}),
            ),
            RouterTarget(
                market_key="CN",
                database_profile_key="cn_landing",
                database_name="style_rotation_cn_etf_jobsearch",
                principal_key="cn_landing_reader",
                allowed_planes=frozenset({"research"}),
            ),
        ),
    )


def _validated_plane(value: str) -> MarketPlane:
    if value in {"research", "product", "active_channel", "export"}:
        return value  # type: ignore[return-value]
    raise LookupError(f"Unknown market plane: {value}")


def _unique_by_market[T: MarketProfile | RouterTarget](
    items: tuple[T, ...], *, label: str
) -> dict[MarketKey, T]:
    result: dict[MarketKey, T] = {}
    for item in items:
        if item.market_key in result:
            raise ValueError(f"Duplicate {label} for market {item.market_key}")
        result[item.market_key] = item
    if not result:
        raise ValueError(f"At least one {label} is required")
    return result
