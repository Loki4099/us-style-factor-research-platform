from __future__ import annotations

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel

_POLICY_RELATIVE_PATH = Path(
    "v0.23/policies/processing_diagnostics.v0.23.0.json"
)


def _default_policy_path() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / _POLICY_RELATIVE_PATH
        if candidate.is_file():
            return candidate
    raise RuntimeError(
        f"processing diagnostic policy was not found: {_POLICY_RELATIVE_PATH}"
    )


DEFAULT_PROCESSING_DIAGNOSTIC_POLICY_PATH = _default_policy_path()

DiagnosticJobState = Literal["queued", "running", "completed", "failed", "cancelled"]
DiagnosticAvailability = Literal[
    "not_requested", "queued", "running", "available", "partial", "failed", "cancelled"
]


class AutomaticProbeBudget(StrictModel):
    terminal_mode: Literal["all_from_base_factor_materialization"]
    maximum_intermediate_nodes: int = Field(ge=0)
    maximum_intermediate_values: int = Field(ge=0)
    over_budget_availability: Literal["partial"]


class BundlePolicy(StrictModel):
    payload_format: Literal["parquet_zstd"]
    partition_unit: Literal["calendar_year"]
    minimum_node_columns_per_chunk: int = Field(ge=1)
    maximum_node_columns_per_chunk: int = Field(ge=1)
    one_artifact_per_node: Literal[False]
    terminal_storage: Literal["reference_base_factor_materialization"]
    overlapping_request_policy: Literal["column_set_coverage_compute_missing"]

    @model_validator(mode="after")
    def validate_chunk_range(self) -> Self:
        if self.minimum_node_columns_per_chunk > self.maximum_node_columns_per_chunk:
            raise ValueError("minimum node column chunk exceeds maximum")
        return self


class DiagnosticPerformanceBudget(StrictModel):
    scenario: str = Field(min_length=1)
    cold_wall_seconds_max: int = Field(ge=1)
    warm_wall_seconds_max: int = Field(ge=1)
    additional_peak_rss_bytes_max: int = Field(ge=1)


class ProcessingDiagnosticPolicy(StrictModel):
    schema_version: Literal["v0.23.processing_diagnostics.v1"]
    policy_version: int = Field(ge=1)
    status: Literal["wp0_frozen"]
    worker_concurrency: Literal[1]
    main_runtime_regression_percent_max: int = Field(ge=0, le=100)
    automatic_probe_budget: AutomaticProbeBudget
    bundle_policy: BundlePolicy
    non_meaningful_operators: tuple[str, ...]
    context_cross_section_policy: Literal["na_when_constant_across_assets"]
    intermediate_direction_policy: Literal["unsigned_unless_explicitly_bound"]
    job_states: tuple[DiagnosticJobState, ...]
    availability_states: tuple[DiagnosticAvailability, ...]
    reason_codes: tuple[str, ...]
    performance_budgets: tuple[DiagnosticPerformanceBudget, ...]

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        for label, values in (
            ("non-meaningful operators", self.non_meaningful_operators),
            ("job states", self.job_states),
            ("availability states", self.availability_states),
            ("reason codes", self.reason_codes),
        ):
            if len(set(values)) != len(values):
                raise ValueError(f"processing diagnostic {label} must be unique")
        if set(self.job_states) != {"queued", "running", "completed", "failed", "cancelled"}:
            raise ValueError("processing diagnostic job state set is incomplete")
        if "context_constant_across_assets" not in self.reason_codes:
            raise ValueError("processing diagnostic reason catalog is incomplete")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def load_processing_diagnostic_policy(
    path: Path = DEFAULT_PROCESSING_DIAGNOSTIC_POLICY_PATH,
) -> ProcessingDiagnosticPolicy:
    return ProcessingDiagnosticPolicy.model_validate_json(path.read_text(encoding="utf-8"))
