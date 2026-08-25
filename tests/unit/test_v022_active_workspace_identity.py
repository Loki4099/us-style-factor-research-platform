from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date
from typing import Any, cast

import pytest

from style_rotation.api.query import _v022_candidate_dataset_members
from style_rotation.v022 import workspace_context as workspace_context_module
from style_rotation.v022.workspace_context import (
    ActiveV022WorkspaceIdentity,
    AssetSelectionRejected,
    GraphWorkspaceContextResolver,
    ResolvedWorkspaceContext,
    active_v022_workspace_identity,
    complete_workspace_identity_for_registry,
)


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def mappings(self) -> _Result:
        return self

    def all(self) -> list[Any]:
        return self._rows

    def one_or_none(self) -> Any | None:
        if len(self._rows) > 1:
            raise AssertionError("Expected at most one test row")
        return self._rows[0] if self._rows else None

    def __iter__(self) -> Any:
        return iter(self._rows)


class _Connection:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.sql = ""
        self.parameters: dict[str, Any] = {}

    def execute(self, statement: object, parameters: dict[str, Any]) -> _Result:
        self.sql = str(statement)
        self.parameters = parameters
        return _Result(self.rows)


class _SequentialConnection:
    def __init__(self, results: list[list[Any]]) -> None:
        self.results = list(results)

    def execute(self, _statement: object, _parameters: dict[str, Any]) -> _Result:
        return _Result(self.results.pop(0))


def _identity() -> ActiveV022WorkspaceIdentity:
    return ActiveV022WorkspaceIdentity(
        asset_registry_release_id=uuid.uuid4(),
        asset_registry_artifact_id=uuid.uuid4(),
        asset_registry_version_number=22005,
        asset_registry_catalog_version="0.22.4",
        asset_registry_as_of_date=date(2026, 6, 30),
        universe_history_id=uuid.uuid4(),
        risk_dataset_publication_id=uuid.uuid4(),
        risk_dataset_artifact_id=uuid.uuid4(),
        risk_dataset_key="us_sp500_free_research_frozen_v5_baseline",
        risk_dataset_version_number=1,
        benchmark_dataset_publication_id=uuid.uuid4(),
        benchmark_dataset_artifact_id=uuid.uuid4(),
        benchmark_dataset_key="us_etf_daily_market_frozen_v6_baseline",
        benchmark_dataset_version_number=1,
        dataset_gate_assessment_id=uuid.uuid4(),
        dataset_gate_artifact_id=uuid.uuid4(),
    )


def test_active_identity_requires_exact_registry_gate_and_both_runtimes() -> None:
    identity = _identity()
    row = {
        field: getattr(identity, field)
        for field in identity.__dataclass_fields__
    }
    connection = _Connection([row])

    actual = active_v022_workspace_identity(cast(Any, connection))

    assert actual == identity
    assert connection.parameters == {
        "registry_release_key": "v022_sp500_asset_registry",
        "registry_catalog_version": "0.22.3",
        "risk_dataset_key": "us_sp500_historical_daily_free_research_v1",
        "risk_dataset_version": 5,
        "benchmark_dataset_key": "us_etf_daily_market_canonical",
        "benchmark_dataset_version": 6,
        "dataset_gate_key": "sp500_free_research_v1",
        "dataset_gate_version": 4,
        "cohort_version": 10,
        "weekly_cohort_key": "sp500_free_research_2007_2026_weekly_v10",
        "monthly_cohort_key": "sp500_free_research_2007_2026_monthly_v10",
    }
    assert "weekly_runtime" in connection.sql
    assert "monthly_runtime" in connection.sql
    assert "artifact_dependency" in connection.sql


def test_candidate_members_use_only_exact_active_dataset_ids() -> None:
    identity = _identity()
    security_id = uuid.uuid4()
    connection = _Connection(
        [
            {
                "security_id": security_id,
                "dataset_key": identity.risk_dataset_key,
                "version_number": identity.risk_dataset_version_number,
            }
        ]
    )

    members = _v022_candidate_dataset_members(cast(Any, connection), identity)

    assert members == {security_id: (identity.risk_dataset_key, 1)}
    assert connection.parameters["risk_dataset"] == identity.risk_dataset_publication_id
    assert (
        connection.parameters["benchmark_dataset"]
        == identity.benchmark_dataset_publication_id
    )
    assert connection.parameters["universe_history"] == identity.universe_history_id
    assert connection.parameters["candidate_group"] is None
    assert "universe_snapshot_member" in connection.sql
    assert "JOIN LATERAL" in connection.sql
    assert "member_count" not in connection.sql
    assert "row_number" not in connection.sql


def test_complete_registry_identity_falls_back_to_the_frozen_stock_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = _identity()
    connection = _Connection([])
    monkeypatch.setattr(
        workspace_context_module,
        "active_v022_workspace_identity",
        lambda _connection: identity,
    )

    actual = complete_workspace_identity_for_registry(
        cast(Any, connection), identity.asset_registry_release_id
    )

    assert actual == identity


def test_explicit_selection_rejects_incomplete_registry_before_any_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workspace_context_module,
        "complete_workspace_identity_for_registry",
        lambda *_args: (_ for _ in ()).throw(LookupError("closure incomplete")),
    )

    with pytest.raises(LookupError, match="closure incomplete"):
        GraphWorkspaceContextResolver().resolve_explicit_selection(
            cast(Any, object()),
            asset_registry_release_id=uuid.uuid4(),
            security_ids=(uuid.uuid4(),),
            data_input_keys=("canonical_market_bars",),
            created_by="researcher",
        )


def test_selection_environment_filters_newer_registry_by_dataset_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_security = uuid.uuid4()
    second_security = uuid.uuid4()
    first_asset = uuid.uuid4()
    second_asset = uuid.uuid4()
    stock_registry = uuid.uuid4()
    etf_registry = uuid.uuid4()
    base = _identity()
    identities = {
        stock_registry: replace(
            base,
            asset_registry_release_id=stock_registry,
            asset_registry_version_number=22004,
        ),
        etf_registry: replace(
            base,
            asset_registry_release_id=etf_registry,
            asset_registry_version_number=23006,
        ),
    }
    connection = _SequentialConnection(
        [
            [
                {
                    "security_id": first_security,
                    "security_key": "us_equity:a",
                    "legacy_asset_id": first_asset,
                    "instrument_type": "Common Stock",
                    "symbol": "A",
                },
                {
                    "security_id": second_security,
                    "security_key": "us_equity:aapl",
                    "legacy_asset_id": second_asset,
                    "instrument_type": "Common Stock",
                    "symbol": "AAPL",
                },
            ],
            [(etf_registry, 23006), (stock_registry, 22004)],
        ]
    )
    monkeypatch.setattr(
        workspace_context_module,
        "complete_workspace_identity_for_registry",
        lambda _connection, registry_id: identities[registry_id],
    )

    def coverage(_connection: Any, identity: ActiveV022WorkspaceIdentity, _assets: Any) -> Any:
        if identity.asset_registry_release_id == etf_registry:
            raise LookupError(
                "No active v0.22 canonical market dataset covers every selected Security"
            )
        return {"dataset_publication_id": identity.risk_dataset_publication_id}

    monkeypatch.setattr(workspace_context_module, "_resolve_active_market_dataset", coverage)
    resolver = GraphWorkspaceContextResolver()
    expected = ResolvedWorkspaceContext({}, {}, "a" * 64, "b" * 64)
    selected: list[uuid.UUID] = []

    def publish(_connection: Any, **kwargs: Any) -> ResolvedWorkspaceContext:
        selected.append(kwargs["asset_registry_release_id"])
        return expected

    monkeypatch.setattr(resolver, "resolve_explicit_selection", publish)

    actual = resolver.resolve_explicit_selection_for_securities(
        cast(Any, connection),
        security_ids=(first_security, second_security),
        data_input_keys=("canonical_market_bars",),
        created_by="researcher",
    )

    assert actual == expected
    assert selected == [stock_registry]


def test_selection_environment_rejects_mixed_asset_groups_before_registry_resolution() -> None:
    stock_security = uuid.uuid4()
    fund_security = uuid.uuid4()
    connection = _SequentialConnection(
        [
            [
                {
                    "security_id": stock_security,
                    "security_key": "us_equity:aapl",
                    "legacy_asset_id": uuid.uuid4(),
                    "instrument_type": "Common Stock",
                    "symbol": "AAPL",
                },
                {
                    "security_id": fund_security,
                    "security_key": "us_etf:spy",
                    "legacy_asset_id": uuid.uuid4(),
                    "instrument_type": "Equity ETF",
                    "symbol": "SPY",
                },
            ]
        ]
    )

    with pytest.raises(AssetSelectionRejected) as caught:
        GraphWorkspaceContextResolver().resolve_explicit_selection_for_securities(
            cast(Any, connection),
            security_ids=(stock_security, fund_security),
            data_input_keys=("canonical_market_bars",),
            created_by="researcher",
        )

    assert caught.value.code == "asset_selection_mixed_group"
    assert caught.value.details["groups"] == ["fund", "stock"]
    assert connection.results == []
