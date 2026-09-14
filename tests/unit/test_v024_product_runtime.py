from __future__ import annotations

import json
import subprocess
import uuid
from datetime import date
from pathlib import Path
from typing import cast

import pytest

from style_rotation.data.refresh.production_current import (
    ProductionCurrentRefreshCommand,
    ProductionCurrentRefreshError,
)
from style_rotation.experiment.schedule import schedule_period_is_complete
from style_rotation.product.runtime import (
    ProductRecommendationError,
    _draft_from_configuration,
)


def _configuration() -> dict[str, object]:
    signal_id = "signal_view." + "a" * 24
    return {
        "selected_signal_bindings": [
            {
                "signal_definition_id": signal_id,
                "source_factor_definition_id": "core.total_return.w20",
                "ordered_transform_document": [{"transform": "cs_rank", "direction": 1}],
                "axis": "security_panel",
            }
        ],
        "model_request": {
            "family_key": "ridge_cross_sectional_regression",
            "ordered_signal_definition_ids": [signal_id],
            "target_key": "forward_rank_h5",
            "training_preset_key": "expanding_daily_ridge_alpha1_standardized_v2",
            "dimension_keys": [],
        },
        "strategy_request": {
            "variant_key": "cross_section_rank_top_k_etf",
            "preset_key": "k3",
            "research_mode": "formal",
            "defense_variant_key": "none",
        },
        "schedule": {"schedule_key": "weekly"},
        "production_binding": {
            "activation_channel": "production_us_etf_exact20",
            "asset_selection": {
                "mode": "subset",
                "security_sids": [
                    "22222222-2222-4222-8222-222222222222",
                    "11111111-1111-4111-8111-111111111111",
                ],
            },
        },
    }


def test_promoted_configuration_reconstructs_one_exact_production_target_draft() -> None:
    draft = _draft_from_configuration(_configuration())

    assert draft.profile == "production_current"
    assert draft.activation_channel == "production_us_etf_exact20"
    assert draft.asset_selection.mode == "subset"
    assert draft.asset_selection.security_sids == tuple(
        sorted(
            (
                uuid.UUID("11111111-1111-4111-8111-111111111111"),
                uuid.UUID("22222222-2222-4222-8222-222222222222"),
            ),
            key=str,
        )
    )
    assert draft.signals[0].definition_id == "core.total_return.w20"
    assert draft.signals[0].transforms[0].transform == "cs_rank"
    assert draft.models[0].ordered_signal_selection_keys == ("signal_0",)
    assert draft.strategies[0].schedules == ("weekly",)
    assert draft.strategies[0].strategy_preset_key == "k3"


def test_product_runtime_rejects_an_incomplete_or_unbound_configuration() -> None:
    with pytest.raises(
        ProductRecommendationError,
        match="product_configuration_is_incomplete",
    ):
        _draft_from_configuration({})

    missing_signal = _configuration()
    model = dict(cast(dict[str, object], missing_signal["model_request"]))
    model["ordered_signal_definition_ids"] = ["signal_view.not-promoted"]
    missing_signal["model_request"] = model
    with pytest.raises(
        ProductRecommendationError,
        match="product_model_signal_binding_is_absent",
    ):
        _draft_from_configuration(missing_signal)


def test_product_target_period_boundary_uses_the_next_exchange_session() -> None:
    assert schedule_period_is_complete(
        date(2026, 9, 4),
        next_session=date(2026, 9, 8),
        schedule_key="weekly",
    )
    assert not schedule_period_is_complete(
        date(2026, 9, 4),
        next_session=date(2026, 9, 8),
        schedule_key="monthly",
    )
    assert schedule_period_is_complete(
        date(2026, 8, 31),
        next_session=date(2026, 9, 1),
        schedule_key="monthly",
    )


def test_product_refresh_boundary_invokes_the_canonical_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "status": "already_current",
        "lane": "us_stock_sp500",
        "activation_channel": "production_us_stock_sp500_current",
        "target_session": "2026-09-04",
        "head_generation": 2,
        "network_request_count": 0,
    }

    lanes = []

    def fake_run(command: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        lane = command[command.index("--lane") + 1]
        lanes.append(lane)
        current = dict(
            payload,
            activation_channel=(
                "production_us_etf_exact20"
                if lane == "us_etf_exact20"
                else "production_us_stock_sp500_current"
            ),
        )
        assert kwargs["check"] is False
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(current), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    service = ProductionCurrentRefreshCommand(
        project_root=Path.cwd(),
        database_url="postgresql://not-logged",
        object_root=Path("data/v024/production-current"),
    )

    result = service.ensure_current("production_us_stock_sp500_current")

    assert lanes == ["us_etf_exact20", "us_stock_sp500"]
    assert result.target_session == "2026-09-04"
    assert result.head_generation == 2
    assert result.network_request_count == 0


def test_product_refresh_boundary_fails_closed_on_an_unusable_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(command: tuple[str, ...], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            2,
            stdout=json.dumps({"status": "blocked_before_network"}),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    service = ProductionCurrentRefreshCommand(
        project_root=Path.cwd(),
        database_url="postgresql://not-logged",
        object_root=Path("data/v024/production-current"),
    )

    with pytest.raises(ProductionCurrentRefreshError, match="blocked_before_network"):
        service.ensure_current("production_us_stock_sp500_current")


@pytest.mark.parametrize(
    "schedule,end,expected",
    [
        ("monthly", date(2026, 9, 11), date(2026, 8, 31)),
        ("weekly", date(2026, 9, 11), date(2026, 9, 11)),
        ("weekly", date(2026, 9, 10), date(2026, 9, 4)),
        ("monthly", date(2026, 8, 31), date(2026, 8, 31)),
    ],
)
def test_due_date_uses_parent_frequency_not_shared_defense_window(
    monkeypatch, schedule, end, expected
):
    from types import SimpleNamespace

    from style_rotation.product import runtime

    plan = SimpleNamespace(
        run_context_request=SimpleNamespace(
            window=SimpleNamespace(
                first_decision_session=date(2026, 8, 1),
                result_end_session=end,
                last_valid_decision_session=date(2026, 9, 4),
            )
        )
    )
    monkeypatch.setattr(
        runtime, "_one_semantic_branch", lambda _: SimpleNamespace(schedule_key=schedule)
    )
    assert (
        runtime._product_due_decision_session(
            plan, activation_channel="production_us_stock_sp500_current"
        )
        == expected
    )


@pytest.mark.parametrize(
    "failed_day,finished_hour,state,expected",
    [
        (date(2026, 9, 4), 10, "failed", False),
        (date(2026, 9, 4), 12, "failed", True),
        (date(2026, 8, 28), 12, "failed", False),
        (date(2026, 8, 31), 12, "completed", False),
    ],
)
def test_recommendation_status_ignores_failures_superseded_by_publication(
    monkeypatch, failed_day, finished_hour, state, expected
):
    from datetime import datetime

    from sqlalchemy import (
        Column,
        Date,
        DateTime,
        MetaData,
        String,
        Table,
        Uuid,
        create_engine,
        insert,
    )

    from style_rotation.product import management

    engine = create_engine("sqlite://")
    table = Table(
        "run",
        MetaData(),
        Column("product_run_id", Uuid, primary_key=True),
        Column("product_version_id", Uuid),
        Column("decision_session", Date),
        Column("finished_at", DateTime),
        Column("status", String),
    )
    table.create(engine)
    version = uuid.uuid4()
    monkeypatch.setattr(management, "_RUN", table)
    with engine.begin() as connection:
        connection.execute(
            insert(table).values(
                product_run_id=uuid.uuid4(),
                product_version_id=version,
                decision_session=failed_day,
                finished_at=datetime(2026, 9, 14, finished_hour),
                status=state,
            )
        )
        assert (
            management._has_newer_failure(
                connection,
                product_version_id=version,
                decision_session=date(2026, 8, 31),
                published_at=datetime(2026, 9, 14, 11),
            )
            is expected
        )
