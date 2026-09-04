from __future__ import annotations

from functools import lru_cache
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _RuntimeSettings(BaseModel):
    """Validated process settings; these are not a published data contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class AutomaticProbeLimits(_RuntimeSettings):
    maximum_intermediate_nodes: int = Field(default=32, ge=0)
    maximum_intermediate_values: int = Field(default=5_000_000, ge=0)
    over_budget_availability: Literal["partial"] = "partial"


class NodeBundleSettings(_RuntimeSettings):
    payload_format: Literal["parquet_zstd"] = "parquet_zstd"
    maximum_node_columns_per_chunk: int = Field(default=32, ge=1)


class DiagnosticPerformanceTarget(_RuntimeSettings):
    scenario: str = Field(min_length=1)
    cold_wall_seconds_max: int = Field(ge=1)
    warm_wall_seconds_max: int = Field(ge=1)
    additional_peak_rss_bytes_max: int = Field(ge=1)


class ProcessingDiagnosticSettings(_RuntimeSettings):
    worker_concurrency: int = Field(default=1, ge=1)
    main_runtime_regression_percent_max: int = Field(default=5, ge=0, le=100)
    automatic_probe_limits: AutomaticProbeLimits = Field(
        default_factory=AutomaticProbeLimits
    )
    node_bundle: NodeBundleSettings = Field(default_factory=NodeBundleSettings)
    performance_targets: tuple[DiagnosticPerformanceTarget, ...] = (
        DiagnosticPerformanceTarget(
            scenario="exact20_2007_2026_three_factor_dual_frequency",
            cold_wall_seconds_max=15,
            warm_wall_seconds_max=3,
            additional_peak_rss_bytes_max=314_572_800,
        ),
    )

    @model_validator(mode="after")
    def validate_scenarios(self) -> Self:
        scenarios = tuple(item.scenario for item in self.performance_targets)
        if len(set(scenarios)) != len(scenarios):
            raise ValueError("processing diagnostic performance scenarios must be unique")
        return self

@lru_cache(maxsize=1)
def default_processing_diagnostic_settings() -> ProcessingDiagnosticSettings:
    """Return immutable defaults without consulting a release file or environment."""

    return ProcessingDiagnosticSettings()
