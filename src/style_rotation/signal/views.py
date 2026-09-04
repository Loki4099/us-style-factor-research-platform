from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.feature_packs import AssetType, ContextBroadcastPolicy
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import ExpressionNode, StrictModel


class CrossSectionalRankStep(StrictModel):
    transform: Literal["cs_rank"] = "cs_rank"
    direction: Literal[-1, 1] = 1


class CrossSectionalZScoreStep(StrictModel):
    transform: Literal["cs_zscore"] = "cs_zscore"


class SignedViewStep(StrictModel):
    transform: Literal["signed_view"] = "signed_view"
    direction: Literal[-1, 1]


class ThresholdStateStep(StrictModel):
    transform: Literal["threshold_state"] = "threshold_state"
    operator: Literal["gt", "gte", "lt", "lte"]
    threshold: float
    true_score: float = 1.0
    false_score: float = 0.0


class CrossEventStep(StrictModel):
    transform: Literal["cross_event"] = "cross_event"
    previous_operator: Literal["gt", "gte", "lt", "lte"]
    previous_threshold: float
    current_operator: Literal["gt", "gte", "lt", "lte"]
    current_threshold: float
    event_score: float = 1.0
    otherwise_score: float = 0.0


SignalTransformStep = Annotated[
    CrossSectionalRankStep
    | CrossSectionalZScoreStep
    | SignedViewStep
    | ThresholdStateStep
    | CrossEventStep,
    Field(discriminator="transform"),
]
_STEP_ADAPTER: TypeAdapter[SignalTransformStep] = TypeAdapter(SignalTransformStep)


class SignalViewCompileRequest(StrictModel):
    definition_id: str
    asset_type: AssetType
    asset_context_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    transforms: tuple[SignalTransformStep, ...] = Field(min_length=1)
    broadcast_context: bool = False


class CompiledSignalView(StrictModel):
    signal_view_id: str
    semantic_version: Literal[1] = 1
    source_definition_id: str
    source_expression_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    asset_type: AssetType
    asset_context_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    expression: ExpressionNode
    transform_document: tuple[dict[str, object], ...]
    context_broadcast_policy: ContextBroadcastPolicy | None = None
    signal_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


def compile_signal_view(request: SignalViewCompileRequest) -> CompiledSignalView:
    definitions = {
        item.definition_id: item for item in load_factor_registry().definitions
    }
    definition = definitions.get(request.definition_id)
    if definition is None:
        raise ValueError(f"unknown factor definition: {request.definition_id}")
    is_context = definition.namespace == "context"
    if is_context and not request.broadcast_context:
        raise ValueError(
            "Context requires an explicit BroadcastContextToSecurityPanel adapter"
        )
    if request.broadcast_context and not is_context:
        raise ValueError(
            "BroadcastContextToSecurityPanel applies only to Context definitions"
        )
    if not is_context and request.asset_type not in definition.applicable_asset_types:
        raise ValueError(
            f"factor definition {request.definition_id} is incompatible with "
            f"{request.asset_type}"
        )
    if is_context and any(
        isinstance(step, (CrossSectionalRankStep, CrossSectionalZScoreStep))
        for step in request.transforms
    ):
        raise ValueError(
            "Context cannot use cross-sectional rank or z-score transforms"
        )

    broadcast_policy = (
        ContextBroadcastPolicy(ordered_definition_ids=(request.definition_id,))
        if is_context
        else None
    )
    field_params: dict[str, object] = {"field_key": request.definition_id}
    if broadcast_policy is not None:
        field_params.update(
            {
                "source_axis": "global_context",
                "adapter": broadcast_policy.adapter,
                "asset_context_fingerprint": request.asset_context_fingerprint,
            }
        )

    expression = ExpressionNode(
        op="Field",
        params=field_params,
        dtype="float64",
        axis="security_panel",
        unit=definition.raw_expression.unit,
    )
    canonical_steps = _canonical_signal_steps(request.transforms)
    transform_document: list[dict[str, object]] = []
    for raw_step in canonical_steps:
        step = _STEP_ADAPTER.validate_python(raw_step)
        document = step.model_dump(mode="json")
        transform_document.append(document)
        if isinstance(step, CrossSectionalRankStep):
            expression = ExpressionNode(
                op="CSRank",
                args=(expression,),
                params={"direction": step.direction},
                dtype="float64",
                axis="security_panel",
                unit="centered_rank",
            )
        elif isinstance(step, CrossSectionalZScoreStep):
            expression = ExpressionNode(
                op="CSZScore",
                args=(expression,),
                dtype="float64",
                axis="security_panel",
                unit="zscore",
            )
        elif isinstance(step, SignedViewStep):
            expression = ExpressionNode(
                op="SignedView",
                args=(expression,),
                params={"direction": step.direction},
                dtype="float64",
                axis="security_panel",
                unit=expression.unit,
            )
        elif isinstance(step, ThresholdStateStep):
            expression = ExpressionNode(
                op="ThresholdState",
                args=(expression,),
                params={
                    "operator": step.operator,
                    "threshold": step.threshold,
                    "true_score": step.true_score,
                    "false_score": step.false_score,
                },
                dtype="float64",
                axis="security_panel",
                unit="state_score",
            )
        else:
            expression = ExpressionNode(
                op="CrossEvent",
                args=(expression,),
                params={
                    "previous_operator": step.previous_operator,
                    "previous_threshold": step.previous_threshold,
                    "current_operator": step.current_operator,
                    "current_threshold": step.current_threshold,
                    "event_score": step.event_score,
                    "otherwise_score": step.otherwise_score,
                },
                dtype="event",
                axis="security_panel",
                unit="event_score",
            )

    canonical = {
        "semantic_version": 1,
        "source_definition_id": request.definition_id,
        "source_expression_fingerprint": definition.expression_fingerprint,
        "asset_type": request.asset_type,
        "asset_context_fingerprint": request.asset_context_fingerprint,
        "transforms": transform_document,
        "expression": expression.model_dump(mode="json"),
        "context_broadcast_policy": (
            broadcast_policy.model_dump(mode="json")
            if broadcast_policy is not None
            else None
        ),
    }
    fingerprint = sha256_hexdigest(canonical)
    return CompiledSignalView(
        signal_view_id=f"signal_view.{fingerprint[:24]}",
        source_definition_id=request.definition_id,
        source_expression_fingerprint=definition.expression_fingerprint,
        asset_type=request.asset_type,
        asset_context_fingerprint=request.asset_context_fingerprint,
        expression=expression,
        transform_document=tuple(transform_document),
        context_broadcast_policy=broadcast_policy,
        signal_fingerprint=fingerprint,
    )


def _canonical_signal_steps(
    steps: tuple[SignalTransformStep, ...],
) -> tuple[SignalTransformStep, ...]:
    """Collapse equivalent directional rank/z-score documents to one identity.

    Older clients encoded rank direction inside ``CSRank`` while the current
    workbench appends ``SignedView``. Both represent the same economic view and
    must not create different fingerprints. State/event pipelines retain their
    exact authored order and are never approximated here.
    """

    if not steps or not isinstance(
        steps[0], (CrossSectionalRankStep, CrossSectionalZScoreStep)
    ):
        return steps
    if any(not isinstance(step, SignedViewStep) for step in steps[1:]):
        return steps
    direction: Literal[-1, 1] = (
        steps[0].direction if isinstance(steps[0], CrossSectionalRankStep) else 1
    )
    for step in steps[1:]:
        assert isinstance(step, SignedViewStep)
        direction = 1 if direction == step.direction else -1
    normalization: SignalTransformStep = (
        CrossSectionalRankStep(direction=1)
        if isinstance(steps[0], CrossSectionalRankStep)
        else CrossSectionalZScoreStep()
    )
    return normalization, SignedViewStep(direction=direction)
