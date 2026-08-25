from __future__ import annotations

from uuid import UUID

from style_rotation.v023.publication import _materialization_dataset_ids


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
