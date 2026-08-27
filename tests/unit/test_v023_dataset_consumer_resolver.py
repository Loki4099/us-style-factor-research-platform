from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest

from style_rotation.data.consumer.exact20_materialization import (
    _cleaning_version_id,
    _consumer_dataset_id,
)
from style_rotation.data.consumer.resolver import (
    DatasetConsumerResolver,
    consumer_channel,
)


class _Result:
    def __init__(self, row: dict[str, object] | None) -> None:
        self._row = row

    def mappings(self) -> _Result:
        return self

    def one_or_none(self) -> dict[str, object] | None:
        return self._row


class _Connection:
    def __init__(self, row: dict[str, object] | None) -> None:
        self.row = row
        self.statement = ""
        self.parameters: dict[str, object] = {}

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, statement: object, parameters: dict[str, object]) -> _Result:
        self.statement = str(statement)
        self.parameters = parameters
        return _Result(self.row)


class _Engine:
    def __init__(self, row: dict[str, object] | None) -> None:
        self.connection = _Connection(row)

    def connect(self) -> _Connection:
        return self.connection


def _row() -> dict[str, object]:
    return {
        "dataset_channel_activation_id": uuid.uuid4(),
        "activation_artifact_id": uuid.uuid4(),
        "sequence_number": 3,
        "dataset_key": "us_daily_market",
        "channel_key": "research_consumable",
        "dataset_revision_manifest_id": uuid.uuid4(),
        "dataset_publication_id": uuid.uuid4(),
        "gate_assessment_id": uuid.uuid4(),
        "activated_at": datetime(2026, 8, 26, tzinfo=UTC),
        "revision_fingerprint": "a" * 64,
        "coverage_start": date(2004, 1, 1),
        "coverage_end": date(2026, 8, 25),
        "quality_status": "passed",
        "dataset_artifact_id": uuid.uuid4(),
        "gate_artifact_id": uuid.uuid4(),
        "product_eligibility": "eligible",
        "activation_status": "published",
        "revision_status": "published",
        "dataset_status": "published",
        "gate_status": "published",
    }


def test_resolver_maps_purpose_and_pins_exact_activation() -> None:
    row = _row()
    engine = _Engine(row)
    resolved = DatasetConsumerResolver(engine).resolve(  # type: ignore[arg-type]
        dataset_key="us_daily_market",
        purpose="research",
        activation_id=row["dataset_channel_activation_id"],  # type: ignore[arg-type]
    )

    assert resolved.revision_fingerprint == "a" * 64
    assert resolved.coverage_end == date(2026, 8, 25)
    assert engine.connection.parameters["channel_key"] == "research_consumable"
    assert "dataset_channel_activation_id=:activation_id" in engine.connection.statement


def test_resolver_rejects_unpublished_or_missing_closure() -> None:
    row = _row()
    row["gate_status"] = "draft"
    with pytest.raises(ValueError, match="unpublished closure"):
        DatasetConsumerResolver(_Engine(row)).resolve(  # type: ignore[arg-type]
            dataset_key="us_daily_market", purpose="export"
        )

    with pytest.raises(LookupError, match="no exact"):
        DatasetConsumerResolver(_Engine(None)).resolve(  # type: ignore[arg-type]
            dataset_key="us_daily_market", purpose="product"
        )


def test_consumer_channels_never_expose_logical_current() -> None:
    assert consumer_channel("research") == "research_consumable"
    assert consumer_channel("product") == "product_consumable"
    assert consumer_channel("export") == "export_consumable"


def test_cleaning_version_identity_includes_implementation_key() -> None:
    definition_id = uuid.UUID(int=1)
    configuration = {"fill_policy": "none"}

    current = _cleaning_version_id(
        cleaning_definition_id=definition_id,
        implementation_key="style_rotation.data.refresh.cleaning",
        implementation_version="v0.23.1",
        configuration=configuration,
    )
    legacy = _cleaning_version_id(
        cleaning_definition_id=definition_id,
        implementation_key="style_rotation.v023.daily_market_cleaning",
        implementation_version="v0.23.1",
        configuration=configuration,
    )

    assert current != legacy


def test_consumer_dataset_identity_includes_calendar_and_cleaning() -> None:
    arguments = {
        "revision_fingerprint": "a" * 64,
        "coverage_end": date(2026, 8, 26),
        "external_import_manifest_id": uuid.UUID(int=1),
        "calendar_version_id": uuid.UUID(int=2),
        "cleaning_version_id": uuid.UUID(int=3),
    }
    current = _consumer_dataset_id(**arguments)

    assert current != _consumer_dataset_id(
        **{**arguments, "calendar_version_id": uuid.UUID(int=4)}
    )
    assert current != _consumer_dataset_id(
        **{**arguments, "cleaning_version_id": uuid.UUID(int=5)}
    )
