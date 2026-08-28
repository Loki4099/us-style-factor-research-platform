from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import Engine, text

from style_rotation.config.settings import Settings, get_settings
from style_rotation.data.acquisition import SourceAcquisitionService
from style_rotation.data.bundle import ReservePublicationService
from style_rotation.data.calendar import CalendarPublicationService, XNYSCalendarGenerator
from style_rotation.data.providers.snapshots import (
    FredCsvSnapshotAdapter,
    YahooYFinanceSnapshotAdapter,
)
from style_rotation.data.publication import CanonicalDataPublicationService


@dataclass(frozen=True, slots=True)
class DailyReserveRefresh:
    target_session: date
    rate_dataset_artifact_id: uuid.UUID
    reserve_dataset_artifact_id: uuid.UUID
    calendar_artifact_id: uuid.UUID
    reused: bool


class DailyReserveRefreshService:
    """Publish the rate/cash closure required by a daily market revision.

    FRED's DGS3MO history is deliberately captured as one small immutable CSV
    snapshot.  The canonical publisher currently consumes one snapshot rather
    than a partition manifest, so attempting an incremental tail here would
    silently discard the historical rates needed by reserve accrual.  Market
    bars remain partition-incremental; this bounded rate series is the explicit
    exception until the common series-revision resolver is introduced.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        settings: Settings | None = None,
        coverage_start: date = date(2004, 12, 31),
    ) -> None:
        self._engine = engine
        self._settings = settings or get_settings()
        self._coverage_start = coverage_start

    def publish(self, *, target_session: date) -> DailyReserveRefresh:
        existing = self._existing(target_session)
        if existing is not None:
            return existing

        acquired = SourceAcquisitionService(
            self._engine,
            YahooYFinanceSnapshotAdapter(self._settings.yahoo_timeout_seconds),
            FredCsvSnapshotAdapter(
                self._settings.fred_csv_url,
                self._settings.fred_timeout_seconds,
            ),
        ).acquire(
            symbols=(),
            start=self._coverage_start,
            end_inclusive=target_session,
            include_market=False,
            include_rate=True,
            rate_series_ids=("DGS3MO",),
        )
        if len(acquired) != 1:
            raise ValueError("daily reserve refresh did not publish one DGS3MO snapshot")

        calendar = CalendarPublicationService(self._engine).publish(
            XNYSCalendarGenerator().generate(self._coverage_start, target_session),
            version_number=self._next_calendar_version("XNYS"),
        )
        rate = CanonicalDataPublicationService(self._engine).publish_rate(
            uuid.UUID(acquired[0].artifact_id),
            version_number=self._next_dataset_version("dgs3mo_canonical"),
        )
        model_artifact_id = self._reserve_model_artifact_id()
        reserve = ReservePublicationService(self._engine).publish(
            rate.artifact_id,
            calendar.artifact_id,
            model_artifact_id,
            version_number=self._next_dataset_version("dgs3mo_reserve_return"),
        )
        return DailyReserveRefresh(
            target_session=target_session,
            rate_dataset_artifact_id=rate.artifact_id,
            reserve_dataset_artifact_id=reserve.artifact_id,
            calendar_artifact_id=calendar.artifact_id,
            reused=rate.reused and reserve.reused and calendar.reused,
        )

    def _existing(self, target_session: date) -> DailyReserveRefresh | None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT rate.artifact_id AS rate_artifact,reserve.artifact_id AS "
                        "reserve_artifact,calendar.artifact_id AS calendar_artifact "
                        "FROM data.dataset_publication reserve JOIN lineage.artifact "
                        "reserve_status ON reserve_status.artifact_id=reserve.artifact_id "
                        "AND reserve_status.status='published' JOIN lineage.artifact_dependency "
                        "rate_dependency ON rate_dependency.artifact_id=reserve.artifact_id "
                        "AND rate_dependency.role='rate_dataset' JOIN data.dataset_publication "
                        "rate ON rate.artifact_id=rate_dependency.depends_on_artifact_id AND "
                        "rate.dataset_key='dgs3mo_canonical' JOIN lineage.artifact_dependency "
                        "calendar_dependency ON calendar_dependency.artifact_id="
                        "reserve.artifact_id "
                        "AND calendar_dependency.role='calendar_version' JOIN "
                        "catalog.calendar_version calendar ON calendar.artifact_id="
                        "calendar_dependency.depends_on_artifact_id WHERE "
                        "reserve.dataset_key='dgs3mo_reserve_return' AND "
                        "reserve.coverage_start<=:target AND reserve.coverage_end>=:target AND "
                        "calendar.coverage_start<=:target AND calendar.coverage_end>=:target "
                        "ORDER BY reserve.version_number DESC LIMIT 1"
                    ),
                    {"target": target_session},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        return DailyReserveRefresh(
            target_session=target_session,
            rate_dataset_artifact_id=row["rate_artifact"],
            reserve_dataset_artifact_id=row["reserve_artifact"],
            calendar_artifact_id=row["calendar_artifact"],
            reused=True,
        )

    def _next_calendar_version(self, calendar_key: str) -> int:
        if calendar_key != "XNYS":
            raise ValueError("unsupported daily reserve calendar")
        with self._engine.connect() as connection:
            value = connection.scalar(
                text(
                    "SELECT COALESCE(MAX(version.version_number),0)+1 "
                    "FROM catalog.calendar_version version JOIN "
                    "catalog.calendar_definition definition ON "
                    "definition.calendar_definition_id="
                    "version.calendar_definition_id WHERE "
                    "definition.calendar_key=:calendar_key"
                ),
                {"calendar_key": calendar_key},
            )
        return int(value)

    def _next_dataset_version(self, dataset_key: str) -> int:
        if dataset_key not in {"dgs3mo_canonical", "dgs3mo_reserve_return"}:
            raise ValueError("unsupported daily reserve dataset")
        with self._engine.connect() as connection:
            value = connection.scalar(
                text(
                    "SELECT COALESCE(MAX(version_number),0)+1 "
                    "FROM data.dataset_publication WHERE dataset_key=:dataset_key"
                ),
                {"dataset_key": dataset_key},
            )
        return int(value)

    def _reserve_model_artifact_id(self) -> uuid.UUID:
        with self._engine.connect() as connection:
            value = connection.scalar(
                text(
                    "SELECT version.artifact_id FROM "
                    "experiment.reserve_return_model_version version JOIN "
                    "experiment.reserve_return_model_definition definition ON "
                    "definition.reserve_return_model_definition_id="
                    "version.reserve_return_model_definition_id JOIN lineage.artifact artifact "
                    "ON artifact.artifact_id=version.artifact_id AND "
                    "artifact.status='published' WHERE definition.model_key="
                    "'dgs3mo_cash_accrual_proxy' ORDER BY version.version_number DESC LIMIT 1"
                )
            )
        if not isinstance(value, uuid.UUID):
            raise LookupError("published DGS3MO reserve model was not found")
        return value
