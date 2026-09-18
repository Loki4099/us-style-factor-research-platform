"""Compact timing views; never send accumulated checkpoint history to the browser."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from style_rotation.api.actor_context import ActorRoleDenied
from style_rotation.product.timing import ProductTimingDailyRecord, TimingProductError
from style_rotation.product.timing_service import ProductTimingService


class TimingTargetWeight(BaseModel):
    security_sid: str
    target_weight: Decimal


class ProductTimingAvailability(BaseModel):
    product_key: str
    product_version_id: UUID
    can_run: bool


class ProductTimingView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["product_timing_view.v1"] = "product_timing_view.v1"
    product_key: str
    product_version_id: UUID | None
    decision_session: date | None
    effective_session: date | None
    known_at: datetime | None
    parent_decision_session: date | None
    state: Literal["neutral", "defensive"] | None
    ready: bool
    raw_value: float | None
    percentile: float | None
    risk_scalar: Decimal | None
    cash_weight: Decimal | None
    emit_target: bool
    target_identity: str | None
    weights: list[TimingTargetWeight]
    published_sessions: tuple[date, ...] = ()
    reused: bool = False


def timing_view(product_key: str, record: ProductTimingDailyRecord | None) -> ProductTimingView:
    event = record.checkpoint.last_event if record is not None else None
    return ProductTimingView(
        product_key=product_key,
        product_version_id=record.product_version_id if record else None,
        decision_session=record.decision_session if record else None,
        effective_session=record.effective_session if record else None,
        known_at=record.known_at if record else None,
        parent_decision_session=record.parent.decision_session if record else None,
        state=event.state_after if event else None,
        ready=event.ready if event else False,
        raw_value=event.observation.raw_value if event else None,
        percentile=event.percentile if event else None,
        risk_scalar=record.risk_scalar if record else None,
        cash_weight=record.cash_weight if record else None,
        emit_target=record.emit_target if record else False,
        target_identity=record.target_identity if record else None,
        weights=[
            TimingTargetWeight(security_sid=sid, target_weight=weight)
            for sid, weight in record.asset_weights
        ]
        if record
        else [],
    )


def product_timing_router(
    service: ProductTimingService | None,
    *,
    require_read: Callable[[], None],
    require_write: Callable[[], None],
    write_enabled: bool = True,
) -> APIRouter:
    """Stable API shape; optional runtime availability is checked at request time."""
    router = APIRouter(tags=["product-timing"])

    def runtime() -> ProductTimingService:
        if service is None:
            raise HTTPException(status_code=503, detail="product_timing_runtime_unavailable")
        return service

    @router.get("/api/v2/current/product-timing", response_model=list[ProductTimingAvailability])
    def availability() -> list[ProductTimingAvailability]:
        require_read()
        can_run = write_enabled
        try:
            require_write()
        except ActorRoleDenied as error:
            if error.required_role != "operator":
                raise
            can_run = False
        except HTTPException as error:
            if error.status_code not in {403, 423}:
                raise
            can_run = False
        return [
            ProductTimingAvailability(
                product_key=key, product_version_id=runtime().product_version(key), can_run=can_run
            )
            for key in runtime().product_keys()
        ]

    @router.get("/api/v2/current/products/{product_key}/timing", response_model=ProductTimingView)
    def current(product_key: str) -> ProductTimingView:
        require_read()
        return timing_view(product_key, runtime().current(product_key))

    @router.post(
        "/api/v2/current/products/{product_key}/timing/run", response_model=ProductTimingView
    )
    def run(product_key: str, expected_product_version_id: UUID | None = None) -> ProductTimingView:
        require_write()
        if (
            expected_product_version_id is not None
            and expected_product_version_id != runtime().product_version(product_key)
        ):
            raise TimingProductError("timing_selected_product_version_changed")
        result = runtime().run_due(product_key)
        return timing_view(product_key, result.current).model_copy(
            update={
                "published_sessions": result.published_sessions,
                "reused": result.reused,
            }
        )

    if not write_enabled:
        router.routes[:] = [r for r in router.routes if "POST" not in getattr(r, "methods", ())]
    return router
