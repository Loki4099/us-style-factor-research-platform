from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from inspect import getsource
from pathlib import Path
from uuid import UUID

import pandas as pd
from sqlalchemy import create_engine

from style_rotation.factor.construction_index import construction_index
from style_rotation.factor.context_input_adapter import ContextInputBatch
from style_rotation.factor.feature_packs import compile_feature_pack_selection
from style_rotation.factor.graph_materialization import (
    _combine_axis_materializations,
    materialize_graph_factor_selection,
    resolve_context_bindings,
)
from style_rotation.factor.market_input_adapter import MarketInputBatch
from style_rotation.factor.materialization import (
    ContextMaterializationBindings,
    FactorMaterializationRequest,
    FactorMaterializationResult,
    FactorMaterializationService,
    ProbeNodeSelection,
    load_factor_materialization_columns,
    load_verified_factor_materialization,
)
from style_rotation.factor.payload_adapter import (
    evaluate_ordered_signal_views,
    load_ordered_factor_panel,
)
from style_rotation.signal.materialization import (
    SignalViewMaterializationService,
    _signal_materialization_dependencies,
    load_verified_signal_panel,
)
from style_rotation.signal.views import (
    CrossSectionalRankStep,
    SignalViewCompileRequest,
    compile_signal_view,
)


def _batch() -> MarketInputBatch:
    sessions = pd.date_range("2006-01-02", periods=300, freq="B")
    rows = []
    for asset_index, asset_id in enumerate(
        (str(UUID(int=2)), str(UUID(int=3))), start=1
    ):
        for ordinal, session in enumerate(sessions, start=1):
            close = 50.0 * asset_index + ordinal * 0.1
            rows.append(
                {
                    "asset_id": asset_id,
                    "session_date": session,
                    "open_raw": close - 0.2,
                    "high_raw": close + 0.5,
                    "low_raw": close - 0.5,
                    "close_raw": close,
                    "close_adj": close,
                    "adjustment_factor": 1.0,
                    "volume_raw": 1_000 + ordinal,
                }
            )
    return MarketInputBatch.from_daily_bars(pd.DataFrame(rows))


def test_materializer_projects_selected_outputs_partitions_and_reuses(tmp_path) -> None:
    calls = 0
    batch = _batch()

    def load(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return batch

    service = FactorMaterializationService(
        create_engine("sqlite://"), cache_root=tmp_path, input_loader=load
    )
    service._input_start = lambda *args: date(2006, 1, 2)  # type: ignore[method-assign]
    request = FactorMaterializationRequest(
        dataset_publication_id=UUID(int=1),
        asset_ids=(UUID(int=2), UUID(int=3)),
        asset_type="etf",
        definition_ids=("core.total_return.w5", "qlib.v0_9_7.KMID"),
        evaluation_start=date(2007, 1, 2),
        evaluation_end=date(2007, 2, 23),
    )

    first = service.materialize(request)
    second = service.materialize(request)
    verified = load_verified_factor_materialization(
        cache_root=tmp_path,
        cache_key=first.cache_key,
    )

    assert calls == 1
    assert not first.reused
    assert second.reused
    assert first.cache_key == second.cache_key
    assert verified.cache_key == first.cache_key
    assert verified.reused
    assert first.definition_count == 2
    assert first.partition_count == 1
    assert first.evaluation_stats is not None
    assert first.evaluation_stats.requested_outputs == 2
    payload = pd.read_parquet(first.cache_directory / "year=2007/factors.parquet")
    assert list(payload.columns) == [
        "asset_id",
        "session_date",
        "core.total_return.w5",
        "qlib.v0_9_7.KMID",
    ]
    panel = load_ordered_factor_panel(
        first,
        ordered_definition_ids=request.definition_ids,
    )
    assert list(panel.columns) == list(request.definition_ids)
    assert panel.index.names == ["session_date", "asset_id"]
    selected = load_factor_materialization_columns(
        first,
        columns=("qlib.v0_9_7.KMID",),
    )
    assert tuple(selected) == ("qlib.v0_9_7.KMID",)
    assert selected["qlib.v0_9_7.KMID"].index.names == ["asset_id", "session_date"]
    assert all(dtype == "float64" for dtype in panel.dtypes.astype(str))
    signal = compile_signal_view(
        SignalViewCompileRequest(
            definition_id=request.definition_ids[0],
            asset_type="etf",
            asset_context_fingerprint="a" * 64,
            transforms=(CrossSectionalRankStep(direction=-1),),
        )
    )
    signals = evaluate_ordered_signal_views(panel, signal_views=(signal,))
    assert list(signals.columns) == [signal.signal_view_id]
    assert signals.index.names == ["session_date", "asset_id"]
    assert signals[signal.signal_view_id].dropna().between(-1.0, 1.0).all()
    signal_service = SignalViewMaterializationService(
        cache_root=tmp_path / "signals"
    )
    first_signals = signal_service.materialize(
        first,
        ordered_definition_ids=request.definition_ids,
        signal_views=(signal,),
        security_id_by_asset_id={UUID(int=2): UUID(int=12), UUID(int=3): UUID(int=13)},
    )
    warm_signals = signal_service.materialize(
        first,
        ordered_definition_ids=request.definition_ids,
        signal_views=(signal,),
        security_id_by_asset_id={UUID(int=2): UUID(int=12), UUID(int=3): UUID(int=13)},
    )
    assert not first_signals.reused
    assert warm_signals.reused
    assert first_signals.cache_key == warm_signals.cache_key
    assert first_signals.signal_count == 1
    signal_payload = pd.read_parquet(
        first_signals.cache_directory / "year=2007/signals.parquet"
    )
    assert list(signal_payload.columns) == [
        "session_date",
        "asset_id",
        signal.signal_view_id,
    ]
    assert set(signal_payload["asset_id"]) == {str(UUID(int=12)), str(UUID(int=13))}
    verified_signal_panel = load_verified_signal_panel(
        cache_root=tmp_path / "signals",
        cache_key=first_signals.cache_key,
    )
    assert tuple(verified_signal_panel.columns) == (
        "session_date",
        "asset_id",
        signal.signal_view_id,
    )
    assert len(verified_signal_panel) == first_signals.row_count


def test_signal_materialization_lineage_is_reusable_across_frequency_graphs() -> None:
    factor_artifact_id = UUID(int=20)
    view_artifact_ids = (UUID(int=21), UUID(int=22))

    dependencies = _signal_materialization_dependencies(
        factor_materialization_artifact_id=factor_artifact_id,
        signal_view_artifact_ids=view_artifact_ids,
    )

    assert [(item.artifact_id, item.role, item.ordinal) for item in dependencies] == [
        (factor_artifact_id, "factor_materialization", 0),
        (view_artifact_ids[0], "compiled_signal_view", 0),
        (view_artifact_ids[1], "compiled_signal_view", 1),
    ]


def test_warm_terminal_cache_computes_only_missing_probe_closure(tmp_path) -> None:
    calls = 0
    batch = _batch()

    def load(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return batch

    definition_id = "qlib.v0_9_7.KMID"
    entry = construction_index().entry(definition_id)
    probe = next(
        node
        for node in entry.graph.nodes
        if node.diagnostic_eligible
        and node.meaningful
        and node.node_fingerprint != entry.graph.stored_terminal_fingerprint
    )
    service = FactorMaterializationService(
        create_engine("sqlite://"),
        cache_root=tmp_path / "factors",
        node_bundle_root=tmp_path / "node-bundles",
        input_loader=load,
    )
    service._input_start = lambda *args: date(2006, 1, 2)  # type: ignore[method-assign]
    base = FactorMaterializationRequest(
        dataset_publication_id=UUID(int=1),
        asset_ids=(UUID(int=2), UUID(int=3)),
        asset_type="etf",
        definition_ids=(definition_id,),
        evaluation_start=date(2007, 1, 2),
        evaluation_end=date(2007, 2, 23),
    )
    probe_request = replace(
        base,
        probe_node_selections=(
            ProbeNodeSelection(definition_id, (probe.node_fingerprint,)),
        ),
    )

    terminal = service.materialize(base)
    probed = service.materialize(probe_request)
    reused = service.materialize(probe_request)

    assert terminal.node_bundles == ()
    assert probed.reused is True
    assert len(probed.node_bundles) == 1
    assert probed.evaluation_stats is not None
    assert probed.evaluation_stats.requested_outputs == 0
    assert probed.evaluation_stats.requested_probe_outputs == 1
    assert reused.evaluation_stats is None
    assert reused.node_bundles[0].reused is True
    assert calls == 2


def test_materializer_supports_context_axis_with_explicit_bindings(tmp_path) -> None:
    sessions = pd.date_range("2006-01-02", periods=300, freq="B")
    index = pd.MultiIndex.from_arrays(
        [["__context__"] * len(sessions), sessions],
        names=["asset_id", "session_date"],
    )
    batch = ContextInputBatch(
        inputs={"SPY.close_adj": pd.Series(range(100, 400), index=index, dtype="float64")},
        session_count=len(sessions),
        eligible_asset_count=287,
        coverage_start=sessions.min(),
        coverage_end=sessions.max(),
    )

    def load_context(*args, **kwargs):  # type: ignore[no-untyped-def]
        return batch

    service = FactorMaterializationService(
        create_engine("sqlite://"),
        cache_root=tmp_path,
        context_input_loader=load_context,
    )
    service._calendar_input_start = lambda *args: date(2006, 1, 2)  # type: ignore[method-assign]
    request = FactorMaterializationRequest(
        dataset_publication_id=UUID(int=1),
        asset_ids=(),
        asset_type="global_context",
        definition_ids=("context.SPY_RET_21",),
        evaluation_start=date(2007, 1, 2),
        evaluation_end=date(2007, 2, 23),
        context_bindings=ContextMaterializationBindings(
            calendar_artifact_id=UUID(int=2),
            evaluation_cohort_version_id=UUID(int=3),
            market_bindings=(),
            rate_bindings=(),
        ),
    )

    first = service.materialize(request)
    second = service.materialize(request)
    payload = pd.read_parquet(first.cache_directory / "year=2007/factors.parquet")

    assert first.asset_count == 1
    assert first.definition_count == 1
    assert second.reused
    assert set(payload["asset_id"]) == {"__context__"}
    manifest = first.manifest_path.read_text(encoding="utf-8")
    assert '"source_asset_count":287' in manifest


def test_graph_composite_uses_the_canonical_factor_cache_root() -> None:
    source = getsource(materialize_graph_factor_selection)

    assert "cache_root=cache_root," in source
    assert "v023_factor_panel_composite" not in source


def test_context_market_binding_uses_the_activated_dataset_only() -> None:
    source = getsource(resolve_context_bindings)

    assert 'dataset_key="us_etf_daily_market_exact20"' in source
    assert "bar.dataset_publication_id=:context_dataset" in source
    assert "ORDER BY (bar.dataset_publication_id=:preferred)" not in source
    assert "count(*) DESC" not in source


def test_axis_composite_broadcasts_context_without_cross_session_fill(tmp_path) -> None:
    sessions = pd.to_datetime(["2007-01-02", "2007-01-03", "2007-01-04"])
    asset_ids = (UUID(int=2), UUID(int=3))
    asset_frame = pd.DataFrame(
        [
            {
                "asset_id": str(asset_id),
                "session_date": session,
                "core.total_return.w20": float(index + ordinal),
            }
            for index, asset_id in enumerate(asset_ids)
            for ordinal, session in enumerate(sessions)
        ]
    )
    context_frame = pd.DataFrame(
        {
            "asset_id": ["__context__", "__context__"],
            "session_date": [sessions[0], sessions[2]],
            "context.SPY_RET_21": [0.1, 0.3],
        }
    )
    asset = _component_result(
        tmp_path / "asset", asset_frame, ("core.total_return.w20",), context=False
    )
    context = _component_result(
        tmp_path / "context", context_frame, ("context.SPY_RET_21",), context=True
    )
    selection = compile_feature_pack_selection(
        (),
        asset_type="etf",
        explicit_definition_ids=("core.total_return.w20", "context.SPY_RET_21"),
        broadcast_context=True,
    )

    combined = _combine_axis_materializations(
        cache_root=tmp_path / "combined",
        selection=selection,
        asset_result=asset,
        context_result=context,
        asset_ids=asset_ids,
    )
    payload = pd.read_parquet(combined.cache_directory / "year=2007/factors.parquet")

    assert list(payload.columns) == [
        "asset_id",
        "session_date",
        "core.total_return.w20",
        "context.SPY_RET_21",
    ]
    assert payload.loc[payload["session_date"] == sessions[1], "context.SPY_RET_21"].isna().all()
    assert set(payload.loc[payload["session_date"] == sessions[0], "context.SPY_RET_21"]) == {0.1}


def _component_result(
    root: Path,
    frame: pd.DataFrame,
    definition_ids: tuple[str, ...],
    *,
    context: bool,
) -> FactorMaterializationResult:
    path = root / "year=2007" / "factors.parquet"
    path.parent.mkdir(parents=True)
    frame.to_parquet(path, index=False)
    document = {
        "cache_key": ("c" if context else "a") * 64,
        "dataset_publication_id": str(UUID(int=1)),
        "evaluation_start": "2007-01-02",
        "evaluation_end": "2007-01-04",
        "effective_start": "2007-01-02",
        "definition_ids": definition_ids,
        "context_bindings": {
            "calendar_artifact_id": str(UUID(int=4)),
            "evaluation_cohort_version_id": str(UUID(int=5)),
            "market_bindings": [],
            "rate_bindings": [],
        } if context else None,
        "partitions": [{"relative_path": "year=2007/factors.parquet"}],
    }
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return FactorMaterializationResult(
        cache_key=document["cache_key"],
        cache_directory=root,
        manifest_path=manifest,
        effective_start=date(2007, 1, 2),
        evaluation_end=date(2007, 1, 4),
        row_count=len(frame),
        asset_count=1 if context else 2,
        definition_count=len(definition_ids),
        partition_count=1,
        reused=False,
        evaluation_stats=None,
    )
