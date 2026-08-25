from __future__ import annotations

from uuid import UUID

from style_rotation.v023.factor_library_api import (
    FeaturePackCompileRequest,
    compile_feature_pack_request,
)
from style_rotation.v023.publication import (
    _compiled_selection_document,
    _compiled_signal_view_document,
    _materialization_dataset_ids,
)
from style_rotation.v023.signal_views import (
    SignalViewCompileRequest,
    SignedViewStep,
    compile_signal_view,
)


def test_materialization_publication_collects_unique_lineage_datasets() -> None:
    document = {
        "dataset_publication_id": str(UUID(int=1)),
        "reference_market_bindings": [
            {"dataset_publication_id": str(UUID(int=2))},
        ],
        "context_bindings": {
            "market_bindings": [
                {"dataset_publication_id": str(UUID(int=2))},
                {"dataset_publication_id": str(UUID(int=3))},
            ],
            "rate_bindings": [
                {"dataset_publication_id": str(UUID(int=4))},
            ],
        },
    }

    assert _materialization_dataset_ids(document) == tuple(UUID(int=value) for value in range(1, 5))


def test_compiled_selection_exposes_every_ordered_feature_identity() -> None:
    selection = compile_feature_pack_request(
        FeaturePackCompileRequest(
            asset_type="stock",
            pack_keys=("core_technical_28", "market_context_19"),
            broadcast_context=True,
        )
    )

    document = _compiled_selection_document(selection.model_dump(mode="json"))

    assert len(document["ordered_feature_versions"]) == 47
    assert [item["ordinal"] for item in document["ordered_feature_versions"]] == list(range(47))
    assert (
        document["ordered_feature_versions"][0]["definition_id"]
        == (selection.ordered_definition_ids[0])
    )
    assert document["ordered_feature_versions"][-1]["stage3_occurrence"].endswith(
        "@BroadcastContextToAssetPanel@3"
    )


def test_signal_view_document_binds_exact_selected_occurrence() -> None:
    selection = compile_feature_pack_request(
        FeaturePackCompileRequest(
            asset_type="stock",
            pack_keys=("core_technical_28", "market_context_19"),
            broadcast_context=True,
        )
    )
    signal = compile_signal_view(
        SignalViewCompileRequest(
            definition_id="context.RSP_SPY_REL_LOGRET_63",
            asset_type="stock",
            asset_context_fingerprint="e" * 64,
            transforms=(SignedViewStep(direction=-1),),
            broadcast_context=True,
        )
    )

    document = _compiled_signal_view_document(signal, selection)

    assert document["source_feature"]["definition_id"] == (
        "context.RSP_SPY_REL_LOGRET_63"
    )
    assert document["source_feature"]["stage3_occurrence"].endswith(
        "@BroadcastContextToAssetPanel@3"
    )
