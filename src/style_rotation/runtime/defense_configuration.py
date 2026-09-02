from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from style_rotation.catalog.runtime_contracts import Key, StrictModel
from style_rotation.core.canonical import sha256_hexdigest

PositionDefenseKey = Literal[
    "NONE",
    "STOP_ATR2",
    "TAKE_ATR3",
    "BOTH_ATR2_ATR3",
]
PositionDefenseRuntimeStatus = Literal["executable", "unavailable"]


class DraftDefenseConfiguration(StrictModel):
    """Editable selection; ``None`` means that the user has not decided yet."""

    portfolio_defense_key: Key | None = None
    position_defense_key: PositionDefenseKey | None = None


class DefenseConfiguration(StrictModel):
    """Complete, compile-time identity for both independent defense domains."""

    portfolio_defense_key: Key
    position_defense_key: PositionDefenseKey


@dataclass(frozen=True, slots=True)
class PositionDefensePolicySpec:
    variant_key: PositionDefenseKey
    version_number: int
    version_id: str
    artifact_fingerprint: str
    name: str
    description: str
    rule: dict[str, object]
    data_requirements: tuple[str, ...]
    supported_frequencies: tuple[Literal["weekly", "monthly"], ...]
    runtime_status: PositionDefenseRuntimeStatus


def _spec(
    variant_key: PositionDefenseKey,
    *,
    name: str,
    description: str,
    rule: dict[str, object],
    data_requirements: tuple[str, ...],
    runtime_status: PositionDefenseRuntimeStatus,
) -> PositionDefensePolicySpec:
    identity = {
        "catalog_type": "position_defense_policy",
        "variant_key": variant_key,
        "version_number": 1,
        "description": description,
        "rule": rule,
        "data_requirements": list(data_requirements),
        "supported_frequencies": ["weekly", "monthly"],
        "runtime_status": runtime_status,
    }
    return PositionDefensePolicySpec(
        variant_key=variant_key,
        version_number=1,
        version_id=str(uuid5(NAMESPACE_URL, f"style-rotation:position-defense:{variant_key}:v1")),
        artifact_fingerprint=sha256_hexdigest(identity),
        name=name,
        description=description,
        rule=rule,
        data_requirements=data_requirements,
        supported_frequencies=("weekly", "monthly"),
        runtime_status=runtime_status,
    )


POSITION_DEFENSE_POLICIES: dict[PositionDefenseKey, PositionDefensePolicySpec] = {
    "NONE": _spec(
        "NONE",
        name="No position defense",
        description="Do not apply an individual-position take-profit or stop-loss rule.",
        rule={"kind": "none"},
        data_requirements=(),
        runtime_status="executable",
    ),
    "STOP_ATR2": _spec(
        "STOP_ATR2",
        name="Stop loss at 2×ATR20",
        description=(
            "Trigger after a strict close breach below entry minus 2×entry ATR20; "
            "execute at the security's next actual open."
        ),
        rule={
            "kind": "entry_atr_exit",
            "stop_atr_multiple": 2,
            "take_atr_multiple": None,
            "trigger": "strict_close_breach",
            "execution": "next_actual_open",
        },
        data_requirements=(
            "canonical_adjusted_ohlc",
            "causal_atr20_entry_snapshot",
            "actual_open_trading_calendar",
        ),
        runtime_status="unavailable",
    ),
    "TAKE_ATR3": _spec(
        "TAKE_ATR3",
        name="Take profit at 3×ATR20",
        description=(
            "Trigger after a strict close breach above entry plus 3×entry ATR20; "
            "execute at the security's next actual open."
        ),
        rule={
            "kind": "entry_atr_exit",
            "stop_atr_multiple": None,
            "take_atr_multiple": 3,
            "trigger": "strict_close_breach",
            "execution": "next_actual_open",
        },
        data_requirements=(
            "canonical_adjusted_ohlc",
            "causal_atr20_entry_snapshot",
            "actual_open_trading_calendar",
        ),
        runtime_status="unavailable",
    ),
    "BOTH_ATR2_ATR3": _spec(
        "BOTH_ATR2_ATR3",
        name="Stop 2×ATR20 and take 3×ATR20",
        description=(
            "Apply both frozen entry-ATR boundaries and execute a triggered exit at "
            "the security's next actual open."
        ),
        rule={
            "kind": "entry_atr_exit",
            "stop_atr_multiple": 2,
            "take_atr_multiple": 3,
            "trigger": "strict_close_breach",
            "execution": "next_actual_open",
        },
        data_requirements=(
            "canonical_adjusted_ohlc",
            "causal_atr20_entry_snapshot",
            "actual_open_trading_calendar",
        ),
        runtime_status="unavailable",
    ),
}


def position_defense_policy(key: PositionDefenseKey) -> PositionDefensePolicySpec:
    return POSITION_DEFENSE_POLICIES[key]


def defense_configuration_reason_codes(
    configuration: DraftDefenseConfiguration,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if configuration.portfolio_defense_key is None:
        reasons.append("portfolio_defense_required")
    if configuration.position_defense_key is None:
        reasons.append("position_defense_required")
    elif position_defense_policy(configuration.position_defense_key).runtime_status != "executable":
        reasons.append("position_exit_runtime_unavailable")
    return tuple(reasons)


def require_executable_defense_configuration(
    configuration: DefenseConfiguration,
) -> None:
    policy = position_defense_policy(configuration.position_defense_key)
    if policy.runtime_status != "executable":
        raise ValueError(
            "position_exit_runtime_unavailable: non-NONE Position Defense cannot "
            "compile until the shared Suite/Product runtime is published"
        )
