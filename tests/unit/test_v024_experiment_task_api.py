from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.compilation import (
    ExperimentCompilation,
    ExperimentCompilationError,
    ExperimentDraftSelection,
    ExperimentWindowChoice,
)
from style_rotation.experiment.run_context import ResolvedRunWindow
from style_rotation.experiment.runtime import (
    ExperimentBranchFailure,
    ExperimentProgressEvent,
    ExperimentTaskSnapshot,
)
from style_rotation.product.promotion import (
    ProductPromotionRequest,
    ProductPromotionResult,
)
from style_rotation.runtime.current_state import ConfiguredCurrentRuntimeState

pytestmark = pytest.mark.usefixtures("frozen_v024_runtime")


class _Reader:
    def database_revision(self) -> str:
        return "v024-test"


class _Tasks:
    def __init__(self) -> None:
        now = datetime.now(UTC)
        self.compiled_experiment_id = uuid.uuid4()
        self.snapshot = ExperimentTaskSnapshot(
            task_id=uuid.uuid4(),
            plan_fingerprint=sha256_hexdigest({"plan": "api"}),
            status="running",
            submitted_at=now,
            updated_at=now,
            events=(
                ExperimentProgressEvent(
                    experiment_run_id=uuid.uuid4(),
                    stage_key="resolve_inputs",
                    completed_units=1,
                    total_units=1,
                    status="completed",
                    updated_at=now,
                ),
            ),
            revision=2,
        )
        self.closed = False
        self.released = False

    def submit(
        self,
        compiled_experiment_id: uuid.UUID,
        *,
        actor_key: str,
        idempotency_key: uuid.UUID,
    ) -> ExperimentTaskSnapshot:
        assert compiled_experiment_id == self.compiled_experiment_id
        assert actor_key == "local"
        assert idempotency_key
        return self.snapshot

    def get(self, task_id: uuid.UUID, *, actor_key: str) -> ExperimentTaskSnapshot:
        assert task_id == self.snapshot.task_id
        assert actor_key == "local"
        return self.snapshot

    def cancel(self, task_id: uuid.UUID, *, actor_key: str) -> ExperimentTaskSnapshot:
        self.get(task_id, actor_key=actor_key)
        self.snapshot = replace(
            self.snapshot,
            status="cancelled",
            revision=self.snapshot.revision + 1,
        )
        return self.snapshot

    def retry(self, task_id: uuid.UUID, *, actor_key: str) -> ExperimentTaskSnapshot:
        self.get(task_id, actor_key=actor_key)
        self.snapshot = replace(
            self.snapshot,
            status="queued",
            cancellation_requested=False,
            revision=self.snapshot.revision + 1,
        )
        return self.snapshot

    def release(self, task_id: uuid.UUID, *, actor_key: str) -> None:
        self.get(task_id, actor_key=actor_key)
        self.released = True

    def close(self) -> None:
        self.closed = True

    def complete_with_result(
        self,
        *,
        path: pd.DataFrame | None = None,
        branch_failure_summary: str | None = None,
    ) -> None:
        if path is None:
            path = pd.DataFrame(
                {
                    "session_date": pd.bdate_range("2020-01-02", periods=5),
                    "gross_nav": [1.0, 1.01, 1.02, 1.03, 1.04],
                    "net_nav": [1.0, 1.005, 1.015, 1.01, 1.03],
                    "benchmark_nav": [1.0, 1.002, 1.004, 1.003, 1.01],
                }
            )
        evaluation = SimpleNamespace(
            evaluation_id=uuid.uuid4(),
            quality_status="warning_risk_free_not_bound",
            windows=pd.DataFrame(
                [
                    {
                        "window_key": "full_history",
                        "requested_start": date(2020, 1, 2),
                        "requested_end": date(2020, 1, 8),
                        "resolved_start": date(2020, 1, 2),
                        "resolved_end": date(2020, 1, 8),
                        "availability_status": "eligible",
                        "exclusion_reason": None,
                    }
                ]
            ),
            metrics=pd.DataFrame(
                [
                    {
                        "window_key": "full_history",
                        "scope": "strategy",
                        "metric_key": "cagr",
                        "value": 0.12,
                        "reason_code": None,
                        "observation_count": len(path),
                    },
                    {
                        "window_key": "full_history",
                        "scope": "strategy",
                        "metric_key": "sharpe_ratio",
                        "value": None,
                        "reason_code": "risk_free_dataset_not_bound",
                        "observation_count": len(path),
                    },
                ]
            ),
        )
        cell = SimpleNamespace(
            timing=None,
            experiment_run_id=uuid.uuid4(),
            strategy=SimpleNamespace(
                request=SimpleNamespace(
                    model_member_id="model.test",
                    strategy_member_id="strategy.test",
                    variant_key="cross_section_rank_top_k_large_cap",
                    preset_key="k10",
                    defense_variant_key="none",
                ),
                schedule=SimpleNamespace(schedule_key="weekly"),
            ),
            backtest=SimpleNamespace(
                result_id=uuid.uuid4(),
                request=SimpleNamespace(cost_profile_key="standard_10bps_per_side"),
                stats=SimpleNamespace(
                    session_count=5,
                    decision_count=1,
                    trade_count=2,
                    unique_traded_security_count=2,
                    input_panel_reused=False,
                    gross_path_reused=False,
                ),
                daily_path=path,
            ),
            evaluation=evaluation,
        )
        context = SimpleNamespace(
            run_context_id="b" * 64,
            asset_pool_revision_id=uuid.uuid4(),
            window=SimpleNamespace(
                requested_start=date(2020, 1, 2),
                requested_end=date(2020, 1, 8),
            ),
        )
        branch_failures = (
            (
                ExperimentBranchFailure(
                    cell_request_id=uuid.uuid4(),
                    experiment_run_id=uuid.uuid4(),
                    stage_key="simulate_backtest",
                    blocked_stages=("evaluate_results",),
                    error_type="PrivateRuntimeError",
                    summary=branch_failure_summary,
                    occurred_at=datetime.now(UTC),
                ),
            )
            if branch_failure_summary is not None
            else ()
        )
        result = SimpleNamespace(
            task_id=self.snapshot.task_id,
            plan_fingerprint=self.snapshot.plan_fingerprint,
            context=context,
            cells=(cell,),
            branch_failures=branch_failures,
            promotion_allowed=not branch_failures,
        )
        self.snapshot = replace(
            self.snapshot,
            status="incomplete" if branch_failures else "completed",
            result=result,  # type: ignore[arg-type]
            revision=self.snapshot.revision + 1,
        )


class _Compiler:
    def __init__(self) -> None:
        self.choice = ExperimentWindowChoice(
            choice_id=sha256_hexdigest({"choice": "api"}),
            policy_choice_key="year_2007",
            label="2007 start",
            is_default=True,
            asset_pool_revision_id=uuid.uuid4(),
            asset_pool_release_fingerprint=sha256_hexdigest({"pool": "api"}),
            asset_selection_mode="all_pool",
            eligibility_algorithm_key="dynamic_time_local_pool_v1",
            selected_security_count=500,
            required_factor_history_sessions=20,
            required_model_readiness_sessions=189,
            minimum_strategy_population=10,
            required_start_population=290,
            active_start_population=500,
            factor_ready_start_population=498,
            expected_member_start_population=500,
            minimum_member_coverage_ratio=0.58,
            minimum_factor_coverage_ratio=0.9,
            history_dataset_roles=("calendar", "valuation_market"),
            result_dataset_roles=("benchmark_market", "calendar", "valuation_market"),
            history_coverage_start=date(2006, 1, 3),
            result_coverage_start=date(2006, 1, 3),
            configuration_coverage_end=date(2026, 6, 30),
            window=ResolvedRunWindow(
                requested_start=date(2007, 1, 3),
                requested_end=date(2026, 6, 30),
                input_history_start=date(2006, 1, 3),
                first_factor_ready_session=date(2006, 2, 1),
                first_model_prediction_session=date(2007, 1, 3),
                first_decision_session=date(2007, 1, 5),
                first_execution_session=date(2007, 1, 8),
                last_valid_decision_session=date(2026, 6, 29),
                last_valid_execution_session=date(2026, 6, 30),
                result_end_session=date(2026, 6, 30),
            ),
        )
        self.selection: ExperimentDraftSelection | None = None
        self.actor_key: str | None = None

    def window_choices(
        self,
        selection: ExperimentDraftSelection,
    ) -> tuple[ExperimentWindowChoice, ...]:
        self.selection = selection
        return (self.choice,)

    def compile(
        self,
        selection: ExperimentDraftSelection,
        *,
        window_choice_id: str,
        actor_key: str,
    ) -> ExperimentCompilation:
        assert window_choice_id == self.choice.choice_id
        self.selection = selection
        self.actor_key = actor_key
        return ExperimentCompilation(
            compiled_experiment_id=uuid.uuid4(),
            plan_fingerprint=sha256_hexdigest({"plan": "compiled-api"}),
            compiled_at=datetime.now(UTC),
            window_choice_id=window_choice_id,
            asset_pool_revision_id=self.choice.asset_pool_revision_id,
            market_execution_environment_key="us_sp500_stock_v1",
            signal_count=1,
            model_count=1,
            branch_count=4,
            schedule_keys=("weekly", "monthly"),
        )


class _Promotions:
    def __init__(self) -> None:
        self.snapshot: ExperimentTaskSnapshot | None = None
        self.request: ProductPromotionRequest | None = None

    def promote(
        self,
        snapshot: ExperimentTaskSnapshot,
        request: ProductPromotionRequest,
    ) -> ProductPromotionResult:
        self.snapshot = snapshot
        self.request = request
        return ProductPromotionResult(
            product_definition_id=uuid.uuid4(),
            product_version_id=uuid.uuid4(),
            product_research_evidence_id=uuid.uuid4(),
            product_key="weekly_momentum",
            version_number=1,
            product_version_fingerprint="a" * 64,
            evidence_fingerprint="b" * 64,
            warning_codes=("historical_membership_retrospective",),
            reused=False,
        )


def _draft_payload() -> dict[str, object]:
    return {
        "profile": "research_backtest",
        "activation_channel": "research_us_stock_sp500_historical",
        "asset_selection": {"mode": "all_pool", "security_sids": []},
        "signals": [
            {
                "selection_key": "momentum",
                "definition_id": "core.total_return.w20",
                "transforms": [{"transform": "cs_rank", "direction": 1}],
                "broadcast_context": False,
            }
        ],
        "models": [
            {
                "selection_key": "ridge",
                "family_key": "ridge_cross_sectional_regression",
                "ordered_signal_selection_keys": ["momentum"],
                "target_key": "forward_rank_h5",
                "training_preset_key": "expanding_daily_ridge_alpha1_standardized_v2",
                "dimension_keys": [],
            }
        ],
        "strategies": [
            {
                "selection_key": "top10",
                "model_selection_key": "ridge",
                "strategy_variant_key": "cross_section_rank_top_k_large_cap",
                "strategy_preset_key": "k10",
                "schedules": ["weekly", "monthly"],
                "research_mode": "exploratory",
                "defense_variant_key": "none",
            }
        ],
    }


def test_current_experiment_task_api_exposes_ephemeral_task_lifecycle() -> None:
    tasks = _Tasks()
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        experiment_tasks=tasks,  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        submitted = client.post(
            "/api/v2/current/experiment-tasks",
            json={
                "compiled_experiment_id": str(tasks.compiled_experiment_id),
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        assert submitted.status_code == 202
        payload = submitted.json()
        assert payload["contract_version"] == "0.24.0"
        assert payload["task_id"] == str(tasks.snapshot.task_id)
        assert payload["status"] == "running"
        assert payload["revision"] == 2
        assert payload["current_stage"] == "resolve_inputs"
        assert payload["completed_stage_count"] == 1
        assert payload["total_stage_count"] == 10
        assert payload["result_available"] is False
        assert payload["attempt_count"] == 0
        assert payload["maximum_attempts"] == 2
        assert payload["cancellation_requested"] is False
        assert payload["retry_available"] is False
        assert payload["current_stage_completed_units"] == 1
        assert payload["current_stage_total_units"] == 1
        assert "stage_diagnostics" not in payload
        assert "result" not in payload
        assert payload["context"]["read_only"] is False

        status = client.get(f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}")
        assert status.status_code == 200
        assert status.json()["task_id"] == str(tasks.snapshot.task_id)
        assert status.headers["ETag"] == '"revision-2"'
        unchanged = client.get(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}",
            headers={"If-None-Match": status.headers["ETag"]},
        )
        assert unchanged.status_code == 304
        assert unchanged.content == b""
        detail = client.get(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/detail"
        )
        assert detail.status_code == 200
        assert detail.json()["stage_diagnostics"][0]["stage_key"] == "resolve_inputs"
        assert len(status.content) < len(detail.content)

        cancelled = client.post(f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        assert cancelled.json()["retry_available"] is True

        retried = client.post(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/retry"
        )
        assert retried.status_code == 202
        assert retried.json()["status"] == "queued"

        tasks.snapshot = replace(tasks.snapshot, status="cancelled")
        released = client.delete(f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}")
        assert released.status_code == 204
        assert tasks.released is True
    assert tasks.closed is True


def test_current_experiment_task_api_stays_fail_closed_without_runtime() -> None:
    client = TestClient(
        create_app(
            _Reader(),  # type: ignore[arg-type]
            current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        )
    )
    response = client.get(f"/api/v2/current/experiment-tasks/{uuid.uuid4()}")
    assert response.status_code == 503
    assert response.json()["code"] == "experiment_task_runtime_unavailable"


def test_maintenance_mode_allows_task_observation_cancel_and_release_only() -> None:
    tasks = _Tasks()
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="maintenance_read_only"),
        experiment_tasks=tasks,  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        compile_response = client.post(
            "/api/v2/current/experiment-compilations",
            json={
                "draft": _draft_payload(),
                "window_choice_id": "a" * 64,
            },
        )
        submitted = client.post(
            "/api/v2/current/experiment-tasks",
            json={
                "compiled_experiment_id": str(tasks.compiled_experiment_id),
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        status = client.get(f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}")
        cancelled = client.post(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/cancel"
        )
        retry = client.post(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/retry"
        )
        released = client.delete(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}"
        )

    assert compile_response.status_code == 423
    assert submitted.status_code == 423
    assert status.status_code == 200
    assert cancelled.status_code == 200
    assert retry.status_code == 423
    assert retry.json()["code"] == "maintenance_read_only"
    assert released.status_code == 204
    assert tasks.released is True


def test_completed_experiment_exposes_a_compact_session_owned_result() -> None:
    tasks = _Tasks()
    tasks.complete_with_result()
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        experiment_tasks=tasks,  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        response = client.get(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/result",
            params={"max_points": 3},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["contract_version"] == "0.24.0"
    assert payload["task_id"] == str(tasks.snapshot.task_id)
    assert payload["quality"] == {
        "state": "warning",
        "codes": ["warning_risk_free_not_bound"],
    }
    assert len(payload["branches"]) == 1
    branch = payload["branches"][0]
    assert branch["schedule_key"] == "weekly"
    assert branch["cost_profile_key"] == "standard_10bps_per_side"
    assert branch["total_path_points"] == 5
    assert branch["returned_path_points"] == 3
    assert branch["series"][0]["session_date"] == "2020-01-02"
    assert branch["series"][-1]["session_date"] == "2020-01-08"
    assert branch["windows"][0]["metrics"][1]["value"] is None


def test_completed_experiment_can_be_explicitly_promoted_to_product() -> None:
    tasks = _Tasks()
    tasks.complete_with_result()
    promotions = _Promotions()
    source_run_id = tasks.snapshot.result.cells[0].experiment_run_id  # type: ignore[union-attr]
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        experiment_tasks=tasks,  # type: ignore[arg-type]
        product_promotions=promotions,
    )

    with TestClient(app) as client:
        response = client.post(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/promote-product",
            json={
                "source_experiment_run_id": str(source_run_id),
                "product_key": "weekly_momentum",
                "display_name": "Weekly Momentum",
                "description": "Promoted research evidence",
                "user_confirmation": True,
            },
        )

    assert response.status_code == 201
    assert response.json()["quality"] == {
        "state": "warning",
        "codes": ["historical_membership_retrospective"],
    }
    assert response.json()["product_key"] == "weekly_momentum"
    assert promotions.snapshot is tasks.snapshot
    assert promotions.request is not None
    assert promotions.request.definition.display_name == "Weekly Momentum"
    assert promotions.request.source_experiment_run_id == source_run_id


def test_product_promotion_requires_explicit_confirmation() -> None:
    tasks = _Tasks()
    tasks.complete_with_result()
    promotions = _Promotions()
    source_run_id = tasks.snapshot.result.cells[0].experiment_run_id  # type: ignore[union-attr]
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        experiment_tasks=tasks,  # type: ignore[arg-type]
        product_promotions=promotions,
    )

    with TestClient(app) as client:
        response = client.post(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/promote-product",
            json={
                "source_experiment_run_id": str(source_run_id),
                "product_key": "weekly_momentum",
                "display_name": "Weekly Momentum",
                "user_confirmation": False,
            },
        )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"
    assert promotions.snapshot is None


def test_running_experiment_result_is_not_readable() -> None:
    tasks = _Tasks()
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        experiment_tasks=tasks,  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        response = client.get(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/result"
        )

    assert response.status_code == 409
    assert response.json()["code"] == "experiment_result_is_not_available"
    assert response.json()["message"] == (
        "The experiment operation conflicts with current state."
    )


def test_result_decimation_preserves_endpoints_nav_peak_and_drawdown_trough() -> None:
    tasks = _Tasks()
    path = pd.DataFrame(
        {
            "session_date": pd.bdate_range("2020-01-02", periods=11),
            "gross_nav": [1.0, 1.02, 1.01, 1.03, 2.0, 1.5, 1.7, 0.9, 1.4, 1.5, 1.6],
            "net_nav": [1.0, 1.02, 1.01, 1.03, 2.0, 1.5, 1.7, 0.9, 1.4, 1.5, 1.6],
            "benchmark_nav": [1.0 + index / 100 for index in range(11)],
        }
    )
    tasks.complete_with_result(path=path)
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        experiment_tasks=tasks,  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        response = client.get(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/result",
            params={"max_points": 4},
        )

    assert response.status_code == 200
    series = response.json()["branches"][0]["series"]
    assert len(series) == 4
    assert [item["session_date"] for item in series] == [
        str(path.iloc[index]["session_date"].date()) for index in (0, 4, 7, 10)
    ]
    assert max(item["net_nav"] for item in series) == 2.0
    assert min(item["drawdown"] for item in series) == -0.55


def test_incomplete_result_keeps_successful_branch_and_sanitized_failure() -> None:
    tasks = _Tasks()
    tasks.complete_with_result(
        branch_failure_summary=(
            'Traceback File "C:\\private\\strategy.py", password=never-publish'
        )
    )
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        experiment_tasks=tasks,  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        summary_response = client.get(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}"
        )
        result_response = client.get(
            f"/api/v2/current/experiment-tasks/{tasks.snapshot.task_id}/result"
        )

    assert summary_response.status_code == 200
    summary = summary_response.json()
    assert summary["status"] == "incomplete"
    assert summary["successful_branch_count"] == 1
    assert summary["failed_branch_count"] == 1
    assert summary["product_promotion_allowed"] is False

    assert result_response.status_code == 200
    payload = result_response.json()
    assert payload["task_status"] == "incomplete"
    assert payload["product_promotion_allowed"] is False
    assert len(payload["branches"]) == 1
    assert len(payload["branch_failures"]) == 1
    public_summary = payload["branch_failures"][0]["summary"]
    assert public_summary == "The experiment runtime recorded an internal error."
    assert "password" not in str(payload)


def test_current_experiment_compiler_resolves_window_then_registers_server_plan() -> None:
    compiler = _Compiler()
    app = create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        experiment_compiler=compiler,  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        window_response = client.post(
            "/api/v2/current/experiment-window-choices",
            json={"draft": _draft_payload()},
        )
        assert window_response.status_code == 200
        choice = window_response.json()["choices"][0]
        assert choice["choice_id"] == compiler.choice.choice_id
        assert choice["window"]["requested_start"] == "2007-01-03"
        assert "asset_pool_revision_id" not in _draft_payload()

        compile_response = client.post(
            "/api/v2/current/experiment-compilations",
            json={
                "draft": _draft_payload(),
                "window_choice_id": choice["choice_id"],
            },
        )
        assert compile_response.status_code == 201
        compiled = compile_response.json()
        assert compiled["contract_version"] == "0.24.0"
        assert compiled["market_execution_environment_key"] == "us_sp500_stock_v1"
        assert compiled["branch_count"] == 4
        assert compiled["schedule_keys"] == ["weekly", "monthly"]
        assert compiler.actor_key == "local"
        assert compiler.selection is not None
        assert compiler.selection.profile == "research_backtest"
        assert compiler.selection.asset_selection.mode == "all_pool"


def test_current_experiment_compiler_stays_fail_closed_without_service() -> None:
    client = TestClient(
        create_app(
            _Reader(),  # type: ignore[arg-type]
            current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
        )
    )
    response = client.post(
        "/api/v2/current/experiment-window-choices",
        json={"draft": _draft_payload()},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "experiment_compiler_unavailable"


def test_current_experiment_draft_rejects_client_owned_pool_and_window_fields() -> None:
    compiler = _Compiler()
    client = TestClient(
        create_app(
            _Reader(),  # type: ignore[arg-type]
            current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
            experiment_compiler=compiler,  # type: ignore[arg-type]
        )
    )
    forged = _draft_payload()
    forged["asset_pool_revision_id"] = str(uuid.uuid4())
    forged["requested_start"] = "2007-01-03"

    response = client.post(
        "/api/v2/current/experiment-window-choices",
        json={"draft": forged},
    )

    assert response.status_code == 422
    assert compiler.selection is None


def test_current_experiment_draft_requires_an_explicit_asset_selection() -> None:
    compiler = _Compiler()
    client = TestClient(
        create_app(
            _Reader(),  # type: ignore[arg-type]
            current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
            experiment_compiler=compiler,  # type: ignore[arg-type]
        )
    )
    draft = _draft_payload()
    draft.pop("asset_selection")

    response = client.post(
        "/api/v2/current/experiment-window-choices",
        json={"draft": draft},
    )

    assert response.status_code == 422
    assert compiler.selection is None


def test_current_experiment_compile_reports_a_stale_window_as_conflict() -> None:
    class _StaleCompiler(_Compiler):
        def compile(
            self,
            selection: ExperimentDraftSelection,
            *,
            window_choice_id: str,
            actor_key: str,
        ) -> ExperimentCompilation:
            del selection, window_choice_id, actor_key
            raise ExperimentCompilationError(
                "experiment_window_choice_is_invalid_or_stale"
            )

    compiler = _StaleCompiler()
    client = TestClient(
        create_app(
            _Reader(),  # type: ignore[arg-type]
            current_runtime_state=ConfiguredCurrentRuntimeState(mode="active"),
            experiment_compiler=compiler,  # type: ignore[arg-type]
        )
    )

    response = client.post(
        "/api/v2/current/experiment-compilations",
        json={
            "draft": _draft_payload(),
            "window_choice_id": compiler.choice.choice_id,
        },
    )

    assert response.status_code == 409
    assert response.json()["code"] == "experiment_window_choice_stale"
