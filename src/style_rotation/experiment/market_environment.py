"""Fail-closed dispatch for market-specific v0.24 execution semantics."""

from __future__ import annotations

import importlib

from style_rotation.catalog.research_methods import (
    MarketExecutionEnvironmentSeed,
    current_research_method_registry,
)
from style_rotation.data.asset_pool import AssetRuntimeScope
from style_rotation.experiment.market import MarketExecutionAdapter


class MarketExecutionEnvironmentError(ValueError):
    """An Asset runtime scope has no unique implemented execution environment."""


def load_market_execution_adapter(
    environment: MarketExecutionEnvironmentSeed,
) -> MarketExecutionAdapter:
    module_name, separator, attribute_name = environment.implementation_key.rpartition(".")
    if not separator:
        raise MarketExecutionEnvironmentError(
            f"market_execution_environment_implementation_is_invalid:{environment.environment_key}"
        )
    try:
        factory = getattr(importlib.import_module(module_name), attribute_name)
        adapter = factory()
    except (AttributeError, ImportError, TypeError) as error:
        raise MarketExecutionEnvironmentError(
            f"market_execution_environment_implementation_is_unavailable:{environment.environment_key}"
        ) from error
    if not isinstance(adapter, MarketExecutionAdapter):
        raise MarketExecutionEnvironmentError(
            f"market_execution_environment_implementation_has_invalid_type:{environment.environment_key}"
        )
    expected = (
        environment.environment_key,
        environment.settlement_policy_key,
        environment.execution_constraint_policy_key,
    )
    observed = (
        adapter.environment_key,
        adapter.settlement_policy_key,
        adapter.execution_constraint_policy_key,
    )
    if observed != expected:
        raise MarketExecutionEnvironmentError(
            f"market_execution_environment_implementation_differs_from_contract:{environment.environment_key}"
        )
    return adapter


def resolve_market_execution_environment(
    scope: AssetRuntimeScope,
) -> MarketExecutionEnvironmentSeed:
    if (
        len(scope.market_keys) != 1
        or len(scope.currencies) != 1
        or len(scope.instrument_families) != 1
        or not scope.calendar_keys
    ):
        raise MarketExecutionEnvironmentError(
            "market_execution_environment_requires_one_market_instrument_family_and_currency"
        )
    market_key = scope.market_keys[0]
    instrument_family = scope.instrument_families[0]
    currency = scope.currencies[0]
    calendars = set(scope.calendar_keys)
    matches = tuple(
        item
        for item in current_research_method_registry().market_execution_environments
        if item.market_key == market_key
        and instrument_family in item.applicable_instrument_families
        and currency in item.supported_currencies
        and calendars.issubset(item.supported_calendar_keys)
    )
    coordinate = f"{market_key}:{instrument_family}:{currency}:{scope.universe_key}"
    if not matches:
        raise MarketExecutionEnvironmentError(
            f"market_execution_environment_is_not_registered:{coordinate}"
        )
    if len(matches) != 1:
        raise MarketExecutionEnvironmentError(
            f"market_execution_environment_is_ambiguous:{coordinate}"
        )
    environment = matches[0]
    if environment.runtime_status != "active":
        raise MarketExecutionEnvironmentError(
            "market_execution_environment_is_not_active:"
            f"{environment.environment_key}:{environment.runtime_status}"
        )
    load_market_execution_adapter(environment)
    return environment


def require_market_execution_environment(
    environment_key: str,
    scope: AssetRuntimeScope,
) -> MarketExecutionEnvironmentSeed:
    environment = resolve_market_execution_environment(scope)
    if environment.environment_key != environment_key:
        raise MarketExecutionEnvironmentError(
            "market_execution_environment_differs_from_resolved_asset_scope"
        )
    return environment


__all__ = [
    "MarketExecutionEnvironmentError",
    "load_market_execution_adapter",
    "require_market_execution_environment",
    "resolve_market_execution_environment",
]
