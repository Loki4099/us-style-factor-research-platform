"""Durable daily timing recommendations; explicit candidate storage, no live activation.

The caller supplies verified ordinary Factor revisions and the legal market calendar.
Recommendations describe intent only; execution/retries remain in the shared backtest
and simulation layer. No database is created or migrated by this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import (
    JSON,
    Column,
    Date,
    ForeignKey,
    MetaData,
    String,
    Table,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Connection, Engine

from style_rotation.catalog.research_contract_types import MarketTimingMethodSeed
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.schedule import schedule_period_is_complete
from style_rotation.strategy.market_timing import (
    ExpandingPercentileStateMachine,
    TimingCheckpoint,
    compose_scalar_target,
)
from style_rotation.strategy.timing_runtime import MarketTimingStream


class TimingProductError(ValueError):
    """A daily publication cannot preserve the pinned Product intent."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProductTimingConfiguration(_Frozen):
    product_version_id: UUID
    contract_release_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    method: MarketTimingMethodSeed
    factor_definition_id: str = Field(min_length=1)
    anchor_security: str = Field(min_length=1)
    anchor_security_sid: UUID
    parent_source: Literal["cross_sectional", "fixed_basket"]
    parent_schedule: Literal["weekly", "monthly"] | None
    parent_configuration_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_start_session: date

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if (self.parent_source == "fixed_basket") != (self.parent_schedule is None):
            raise ValueError("A fixed basket has no recurring parent rebalance schedule")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


class ProductParentTarget(_Frozen):
    target_id: str = Field(min_length=1)
    source_configuration_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_session: date
    known_at: datetime
    asset_weights: tuple[tuple[str, Decimal], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_parent(self) -> Self:
        if self.known_at.utcoffset() is None:
            raise ValueError("Parent target known_at must be timezone-aware")
        names = tuple(key for key, _ in self.asset_weights)
        if names != tuple(sorted(set(names))) or any(not key for key in names):
            raise ValueError("Parent weights must have unique sorted Security identities")
        if any(not weight.is_finite() or weight < 0 for _, weight in self.asset_weights):
            raise ValueError("Parent weights must be finite and long-only")
        if sum((weight for _, weight in self.asset_weights), Decimal(0)) > 1:
            raise ValueError("Parent target cannot borrow")
        return self


class ProductTimingInputLineage(_Frozen):
    asset_pool_revision_id: UUID
    quality_gate_id: UUID
    calendar_revision_id: UUID
    factor_dataset_revision_id: UUID
    production_head_generation: int = Field(ge=1)


class ProductTimingDailyRecord(_Frozen):
    product_version_id: UUID
    configuration_fingerprint: str
    calendar_revision_id: UUID
    decision_session: date
    effective_session: date
    known_at: datetime
    decision_cutoff_at: datetime
    checkpoint: TimingCheckpoint
    observation_history_fingerprint: str
    parent: ProductParentTarget
    asset_weights: tuple[tuple[str, Decimal], ...]
    cash_weight: Decimal
    risk_scalar: Decimal
    emit_target: bool
    target_identity: str
    previous_record_fingerprint: str | None
    production_input_lineage: ProductTimingInputLineage | None = None

    @model_validator(mode="after")
    def validate_record(self) -> Self:
        event = self.checkpoint.last_event
        if event is None or event.observation.session_date != self.decision_session:
            raise ValueError("Timing daily checkpoint does not match the publication session")
        if self.effective_session <= self.decision_session:
            raise ValueError("Timing target cannot execute on the decision session")
        if (
            self.known_at.utcoffset() is None
            or self.decision_cutoff_at.utcoffset() is None
            or self.known_at > self.decision_cutoff_at
        ):
            raise ValueError("Timing publication requires causal timezone-aware availability")
        if self.parent.decision_session > self.decision_session:
            raise ValueError("Timing parent target is from a future session")
        if self.production_input_lineage is not None:
            lineage = self.production_input_lineage
            if (
                lineage.calendar_revision_id != self.calendar_revision_id
                or str(lineage.factor_dataset_revision_id)
                != self.checkpoint.input_binding.factor_series_revision_id
            ):
                raise ValueError("Timing production lineage differs from consumed revisions")
        if (
            self.known_at != max(self.parent.known_at, event.observation.known_at)
            or self.decision_cutoff_at != event.observation.decision_cutoff
        ):
            raise ValueError("Timing publication availability differs from its inputs")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


# Candidate v0.25 tables, separate from the active v0.24 metadata. A release migration
# must explicitly install these tables. Tests use schema translation into SQLite.
TIMING_METADATA = MetaData(schema="product")
_CONFIGURATION = Table(
    "timing_configuration",
    TIMING_METADATA,
    Column("product_version_id", String(36), primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("document", JSON, nullable=False),
    Column("head_fingerprint", String(64)),
)
_DAILY = Table(
    "timing_daily_state",
    TIMING_METADATA,
    Column(
        "product_version_id",
        String(36),
        ForeignKey("product.timing_configuration.product_version_id"),
        primary_key=True,
    ),
    Column("decision_session", Date, primary_key=True),
    Column("fingerprint", String(64), nullable=False, unique=True),
    Column("document", JSON, nullable=False),
)


class ProductTimingStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def register(self, configuration: ProductTimingConfiguration) -> None:
        """Persist a candidate configuration, without creating an active deployment."""
        with self.engine.begin() as connection:
            self.register_on_connection(connection, configuration)

    @staticmethod
    def register_on_connection(
        connection: Connection,
        configuration: ProductTimingConfiguration,
        *,
        allow_insert: bool = True,
    ) -> None:
        """Join the caller's Product transaction; never commit or open another connection.

        The promotion caller holds the owning Product definition lock. Standalone
        registration retains the original uniqueness constraint behavior.
        """
        configuration = ProductTimingConfiguration.model_validate_json(
            configuration.model_dump_json()
        )
        row = (
            connection.execute(
                select(_CONFIGURATION).where(
                    _CONFIGURATION.c.product_version_id == str(configuration.product_version_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is not None:
            if row["fingerprint"] != configuration.fingerprint:
                raise TimingProductError("timing_product_version_is_immutable")
            if sha256_hexdigest(row["document"]) != row["fingerprint"]:
                raise TimingProductError("timing_configuration_payload_is_corrupt")
            return
        if not allow_insert:
            raise TimingProductError("timing_product_configuration_is_absent")
        connection.execute(
            insert(_CONFIGURATION).values(
                product_version_id=str(configuration.product_version_id),
                fingerprint=configuration.fingerprint,
                document=configuration.model_dump(mode="json"),
                head_fingerprint=None,
            )
        )

    def configuration(self, version_id: UUID) -> ProductTimingConfiguration:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(_CONFIGURATION).where(
                        _CONFIGURATION.c.product_version_id == str(version_id)
                    )
                )
                .mappings()
                .one()
            )
            result = ProductTimingConfiguration.model_validate(row["document"])
            if result.fingerprint != row["fingerprint"]:
                raise TimingProductError("timing_configuration_payload_is_corrupt")
            return result

    def read(
        self, version_id: UUID, session: date | None = None
    ) -> ProductTimingDailyRecord | None:
        with self.engine.connect() as connection:
            query = select(_DAILY).where(_DAILY.c.product_version_id == str(version_id))
            if session is None:
                query = query.join(
                    _CONFIGURATION,
                    (_CONFIGURATION.c.product_version_id == _DAILY.c.product_version_id)
                    & (_CONFIGURATION.c.head_fingerprint == _DAILY.c.fingerprint),
                )
            else:
                query = query.where(_DAILY.c.decision_session == session)
            row = connection.execute(query).mappings().one_or_none()
            if row is None:
                return None
            record = ProductTimingDailyRecord.model_validate(row["document"])
            if record.fingerprint != row["fingerprint"] or record.product_version_id != version_id:
                raise TimingProductError("timing_daily_payload_is_corrupt")
            return record

    def publish(self, record: ProductTimingDailyRecord) -> bool:
        """CAS head and daily state in one transaction; return True for exact replay."""
        version_id = str(record.product_version_id)
        with self.engine.begin() as connection:
            config = (
                connection.execute(
                    select(_CONFIGURATION)
                    .where(_CONFIGURATION.c.product_version_id == version_id)
                    .with_for_update()
                )
                .mappings()
                .one()
            )
            if config["fingerprint"] != record.configuration_fingerprint:
                raise TimingProductError("timing_configuration_binding_differs")
            existing = (
                connection.execute(
                    select(_DAILY).where(
                        _DAILY.c.product_version_id == version_id,
                        _DAILY.c.decision_session == record.decision_session,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                if existing["fingerprint"] != record.fingerprint:
                    raise TimingProductError("timing_conflicting_daily_replay")
                if sha256_hexdigest(existing["document"]) != existing["fingerprint"]:
                    raise TimingProductError("timing_daily_payload_is_corrupt")
                return True
            previous = record.previous_record_fingerprint
            if config["head_fingerprint"] != previous:
                raise TimingProductError("timing_head_changed_retry_required")
            # Validate even callers using model_copy, which does not run Pydantic validators.
            record = ProductTimingDailyRecord.model_validate(record.model_dump(mode="json"))
            configuration = ProductTimingConfiguration.model_validate(config["document"])
            if configuration.fingerprint != config["fingerprint"]:
                raise TimingProductError("timing_configuration_payload_is_corrupt")
            checkpoint = record.checkpoint
            if (
                checkpoint.rule != configuration.method.rule
                or checkpoint.input_binding.factor_definition_id
                != configuration.factor_definition_id
                or checkpoint.input_binding.anchor_security != configuration.anchor_security
            ):
                raise TimingProductError("timing_checkpoint_configuration_differs")
            target = compose_scalar_target(
                dict(record.parent.asset_weights), checkpoint.state, configuration.method.allocation
            )
            if (
                target.asset_weights != record.asset_weights
                or target.cash_weight != record.cash_weight
                or target.risk_scalar != record.risk_scalar
            ):
                raise TimingProductError("timing_persisted_target_differs_from_composition")
            if previous is not None:
                previous_day = connection.execute(
                    select(_DAILY.c.decision_session).where(
                        _DAILY.c.product_version_id == version_id,
                        _DAILY.c.fingerprint == previous,
                    )
                ).scalar_one()
                if record.decision_session <= previous_day:
                    raise TimingProductError("timing_head_must_advance")
            condition = (
                _CONFIGURATION.c.head_fingerprint.is_(None)
                if previous is None
                else _CONFIGURATION.c.head_fingerprint == previous
            )
            changed = connection.execute(
                update(_CONFIGURATION)
                .where(
                    _CONFIGURATION.c.product_version_id == version_id,
                    condition,
                )
                .values(head_fingerprint=record.fingerprint)
            )
            if changed.rowcount != 1:
                raise TimingProductError("timing_head_changed_retry_required")
            connection.execute(
                insert(_DAILY).values(
                    product_version_id=version_id,
                    decision_session=record.decision_session,
                    fingerprint=record.fingerprint,
                    document=record.model_dump(mode="json"),
                )
            )
            return False


class ProductTimingRuntime:
    def __init__(self, store: ProductTimingStore) -> None:
        self.store = store

    def run_pending(
        self,
        product_version_id: UUID,
        *,
        stream: MarketTimingStream,
        calendar_revision_id: UUID,
        calendar: tuple[date, ...],
        parents: Mapping[date, ProductParentTarget],
        production_input_lineage: ProductTimingInputLineage | None = None,
    ) -> tuple[ProductTimingDailyRecord, ...]:
        """Catch up every completed session in order; a failed day stops later publication.

        Called after the data refresh has supplied an exact revision. Polling with no
        new completed sessions is read-only. Initial bootstrap requires a legal parent.
        """
        head = self.store.read(product_version_id)
        if any(day != parent.decision_session for day, parent in parents.items()):
            raise TimingProductError("timing_parent_date_key_differs")
        if head is None and not parents:
            raise TimingProductError("timing_initial_parent_is_absent")
        start = min(parents) if head is None else head.decision_session
        result: list[ProductTimingDailyRecord] = []
        for index, event in enumerate(stream.events):
            day = event.observation.session_date
            if day < start or (head is not None and day == start):
                continue
            prefix = MarketTimingStream(stream.binding, stream.rule, stream.events[: index + 1])
            record, _ = self.run_day(
                product_version_id,
                stream=prefix,
                calendar_revision_id=calendar_revision_id,
                calendar=calendar,
                parent=parents.get(day),
                production_input_lineage=production_input_lineage,
            )
            result.append(record)
        return tuple(result)

    def run_day(
        self,
        product_version_id: UUID,
        *,
        stream: MarketTimingStream,
        calendar_revision_id: UUID,
        calendar: tuple[date, ...],
        parent: ProductParentTarget | None = None,
        production_input_lineage: ProductTimingInputLineage | None = None,
    ) -> tuple[ProductTimingDailyRecord, bool]:
        configuration = self.store.configuration(product_version_id)
        if (
            stream.binding.factor_definition_id != configuration.factor_definition_id
            or stream.binding.anchor_security != configuration.anchor_security
            or stream.rule != configuration.method.rule
        ):
            raise TimingProductError("timing_stream_configuration_differs")
        if not calendar or tuple(sorted(set(calendar))) != calendar:
            raise TimingProductError("timing_calendar_is_not_ordered_unique")
        event = stream.events[-1]
        today = event.observation.session_date
        following = dict(zip(calendar[:-1], calendar[1:], strict=True))
        if today not in following:
            raise TimingProductError("timing_next_legal_session_is_absent")
        dates = tuple(item.observation.session_date for item in stream.events)
        if dates[0] != configuration.history_start_session:
            raise TimingProductError("timing_history_start_differs_from_configuration")
        if dates != tuple(day for day in calendar if dates[0] <= day <= today):
            raise TimingProductError("timing_daily_observation_grid_is_incomplete")
        existing = self.store.read(product_version_id, today)
        head = self.store.read(product_version_id)
        # Exact reruns rebuild against the original predecessor, even after later days publish.
        if existing is not None:
            previous = existing.previous_record_fingerprint
            if previous is None:
                head = None
            else:
                index = calendar.index(today)
                head = self.store.read(product_version_id, calendar[index - 1])
                if head is None or head.fingerprint != previous:
                    raise TimingProductError("timing_predecessor_is_absent")
        if head is not None and following.get(head.decision_session) != today:
            raise TimingProductError("timing_daily_catchup_required")
        machine = ExpandingPercentileStateMachine(stream.binding, stream.rule)
        matched_previous = head is None
        observations: list[dict[str, object]] = []
        for item in stream.events:
            machine.observe(item.observation)
            observations.append(item.observation.model_dump(mode="json"))
            if head is not None and item.observation.session_date == head.decision_session:
                # New immutable Factor revisions may append sessions, never silently rewrite
                # consumed history. Revision identity is retained on every daily record.
                expected = head.checkpoint.model_dump(mode="json", exclude={"input_binding"})
                actual = machine.checkpoint().model_dump(mode="json", exclude={"input_binding"})
                if (
                    expected != actual
                    or sha256_hexdigest(observations) != head.observation_history_fingerprint
                ):
                    raise TimingProductError("timing_consumed_history_changed")
                matched_previous = True
        if not matched_previous:
            raise TimingProductError("timing_previous_history_is_absent")
        parent_due = configuration.parent_schedule is not None and schedule_period_is_complete(
            today,
            next_session=following[today],
            schedule_key=configuration.parent_schedule,
        )
        if head is None or parent_due:
            if parent is None:
                raise TimingProductError("timing_legal_parent_target_is_required")
        elif parent is not None:
            raise TimingProductError("timing_parent_update_is_not_due")
        if parent is not None:
            if (
                parent.source_configuration_fingerprint
                != configuration.parent_configuration_fingerprint
            ):
                raise TimingProductError("timing_parent_configuration_differs")
            if (
                parent.decision_session != today
                or parent.known_at > event.observation.decision_cutoff
            ):
                raise TimingProductError("timing_parent_is_not_known_at_decision")
            if head is None and configuration.parent_schedule is not None and not parent_due:
                raise TimingProductError("timing_initial_parent_must_be_a_legal_rebalance")
        elif head is not None:
            parent = head.parent
        assert parent is not None
        overlay = compose_scalar_target(
            dict(parent.asset_weights), event.state_after, configuration.method.allocation
        )
        emit = head is None or parent_due or event.state_before != event.state_after
        target_identity = (
            sha256_hexdigest(
                {
                    "configuration": configuration.fingerprint,
                    "parent": parent.model_dump(mode="json"),
                    "decision_session": today,
                    "effective_session": following[today],
                    "factor_revision": stream.binding.factor_series_revision_id,
                    "calendar_revision": calendar_revision_id,
                    "target": overlay,
                }
            )
            if emit
            else head.target_identity
            if head is not None
            else ""
        )
        record = ProductTimingDailyRecord(
            product_version_id=product_version_id,
            configuration_fingerprint=configuration.fingerprint,
            calendar_revision_id=calendar_revision_id,
            decision_session=today,
            effective_session=following[today],
            known_at=max(parent.known_at, event.observation.known_at),
            decision_cutoff_at=event.observation.decision_cutoff,
            checkpoint=machine.checkpoint(),
            parent=parent,
            observation_history_fingerprint=sha256_hexdigest(observations),
            asset_weights=overlay.asset_weights,
            cash_weight=overlay.cash_weight,
            risk_scalar=overlay.risk_scalar,
            emit_target=emit,
            target_identity=target_identity,
            previous_record_fingerprint=None if head is None else head.fingerprint,
            production_input_lineage=production_input_lineage,
        )
        return record, self.store.publish(record)
