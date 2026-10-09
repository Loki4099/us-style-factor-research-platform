from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace

import pytest

from style_rotation.experiment.factor_session import window_projection
from style_rotation.experiment.framework_session import FrameworkDraft, FrameworkSessionService
from style_rotation.experiment.framework_snapshot import (
    build_framework_snapshot,
    resolve_snapshot_window,
)
from style_rotation.signal.materialization import SignalMaterializationService
from tests.unit import test_v026_factor_data as fixtures
from tests.unit.test_v026_factor_execution import selection
from tests.unit.test_v030_owned_unified import Assets

system = fixtures.system


@contextmanager
def compiler(setup, tmp_path, monkeypatch):
    data, boundary, frames, _, _, _ = setup
    data._contexts._unified_assets = Assets(setup)
    for role in ("valuation_market", "benchmark_market"):
        frames[role]["open_adj"] = frames[role].close_adj
    load = boundary.load_dataset

    def compatible(pool, **kwargs):
        kwargs["start"] = kwargs.get("start") or pool.coverage_start
        kwargs["end"] = kwargs.get("end") or pool.coverage_end
        return load(pool, **kwargs)

    monkeypatch.setattr(boundary, "load_dataset", compatible)
    with ThreadPoolExecutor(max_workers=1) as lane:
        yield FrameworkSessionService(
            boundary,
            data._contexts,
            data._factors,
            SignalMaterializationService(cache_root=tmp_path / "signals"),
            data_root=tmp_path,
            execution_lane=lane,
        )


def update_role(boundary, *, start=None, end=None, remove=False):
    for key, pool in list(boundary.pools.items()):
        bindings = []
        for binding in pool.bindings:
            if binding.dataset_role == "equal_weight_benchmark":
                if remove:
                    continue
                binding = replace(
                    binding,
                    coverage_start=start or binding.coverage_start,
                    coverage_end=end or binding.coverage_end,
                )
            bindings.append(binding)
        boundary.pools[key] = replace(pool, bindings=tuple(bindings))


@pytest.mark.parametrize("boundary_kind", ["later_start", "earlier_end"])
def test_external_coverage_constrains_automatic_owned_compile(
    system, tmp_path, monkeypatch, boundary_kind
):
    _, boundary, _, _, sessions, _ = system
    if boundary_kind == "later_start":
        update_role(boundary, start=sessions[200].date())
    else:
        update_role(boundary, end=sessions[-10].date())
    with compiler(system, tmp_path, monkeypatch) as service:
        compiled = service.compile_unified(
            FrameworkDraft(selection=selection(system)), actor="coverage"
        )
        plan = service.plans[compiled.compiled_id]
        assert all(c.unified_investment is not None for c in plan.owned_contexts)
        if boundary_kind == "later_start":
            assert compiled.history_start == sessions[200].date()
            # Relative-return history needs 63 observations and timing needs 20 more.
            assert compiled.start >= sessions[283].date()
        else:
            assert compiled.end == sessions[-10].date()
            from style_rotation.experiment.signal_dates import factor_signal_ends
            ends = factor_signal_ends(selection(system), compiled.end, "US")
            assert all(c.window.result_end_session <= compiled.end for c in plan.owned_contexts)
            assert all(c.window.result_end_session in set(ends.values()) for c in plan.owned_contexts)


def test_missing_external_binding_is_rejected_before_asset_reads(system, tmp_path, monkeypatch):
    _, boundary, _, _, _, _ = system
    update_role(boundary, remove=True)
    with compiler(system, tmp_path, monkeypatch) as service:

        def forbidden(*args, **kwargs):
            pytest.fail("asset reads started before checking declared dependencies")

        monkeypatch.setattr(service.contexts._unified_assets, "security_reference", forbidden)
        with pytest.raises(
            ValueError, match="factor_input_dataset_unavailable.*equal_weight_benchmark"
        ):
            service.compile_unified(FrameworkDraft(selection=selection(system)), actor="missing")


def test_prebuilt_snapshot_cannot_bypass_external_coverage(system, tmp_path, monkeypatch):
    _, boundary, _, _, sessions, _ = system
    with compiler(system, tmp_path, monkeypatch) as service:
        projection = window_projection(service, selection(system))
        draft = FrameworkDraft(selection=projection)
        snapshot = build_framework_snapshot(service, draft)
        update_role(boundary, start=sessions[200].date())
        changed = replace(
            snapshot, pools=tuple(boundary.pools[p.activation_channel] for p in snapshot.pools)
        )
        with pytest.raises(ValueError, match="snapshot_outside_declared_dependency_coverage"):
            resolve_snapshot_window(service, draft, changed, profile="research_backtest")
