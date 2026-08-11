from __future__ import annotations

import pytest

from style_rotation.v022.shadow_dual_run import (
    RuntimeCapability,
    RuntimeContract,
    worker_supports,
)


def _capability(
    runtime: RuntimeContract = "v0.22",
    *,
    compiler: str = "compiler-22.0",
    executor: str = "executor-22.0",
    environment: str = "a" * 64,
    key: str = "deterministic-product-decision",
) -> RuntimeCapability:
    return RuntimeCapability(
        runtime,
        compiler,
        executor,
        environment,
        key,
    )


def test_worker_capability_requires_an_exact_frozen_match() -> None:
    required = _capability()

    assert worker_supports(required, (required,)) is True
    assert worker_supports(required, (_capability(executor="executor-22.1"),)) is False
    assert worker_supports(required, (_capability(environment="b" * 64),)) is False
    assert worker_supports(required, (_capability(key="research-graph"),)) is False


def test_one_worker_can_advertise_n_and_n_minus_one_without_cross_claiming() -> None:
    v021 = _capability(
        "v0.21",
        compiler="compiler-21.9",
        executor="executor-21.9",
        key="legacy-product-decision",
    )
    v022 = _capability()
    advertised = (v021, v022)

    assert worker_supports(v021, advertised) is True
    assert worker_supports(v022, advertised) is True
    assert worker_supports(
        _capability("v0.21", compiler="compiler-21.8", executor="executor-21.9"),
        advertised,
    ) is False


@pytest.mark.parametrize(
    "capability",
    (
        _capability(compiler=""),
        _capability(environment="not-a-hash"),
        _capability(key=" "),
    ),
)
def test_invalid_worker_capability_fails_closed(capability: RuntimeCapability) -> None:
    with pytest.raises(ValueError):
        worker_supports(capability, ())
