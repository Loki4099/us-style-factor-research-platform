from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

from style_rotation.persistence.database import reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.payload_runtime import StagedPartitionPayload
from style_rotation.runtime.trainable_aggregation_publication import (
    StagedTrainableFoldCheckpoint,
    TrainablePublicationError,
    persist_trainable_fold_checkpoint,
)

pytestmark = pytest.mark.integration
DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_fold_checkpoint_write_requires_the_current_fencing_token() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    work_id = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO workspace.v022_graph_work_item (
                  graph_work_item_id,execution_fingerprint,work_kind,status,
                  lease_owner,lease_expires_at,lease_generation,fencing_token,
                  attempt_count
                ) VALUES (
                  :id,:fingerprint,'aggregation','running','worker-a',
                  now()+interval '5 minutes',1,7,1
                )
                """
            ),
            {"id": work_id, "fingerprint": "a" * 64},
        )
    checkpoint = StagedTrainableFoldCheckpoint(
        fold_ordinal=0,
        fold_fingerprint="b" * 64,
        checkpoint_fingerprint="c" * 64,
        model_state=_payload("d"),
        predictions=_payload("e"),
    )

    persisted = persist_trainable_fold_checkpoint(
        engine,
        graph_work_item_id=work_id,
        member_ordinal=0,
        matrix_fingerprint="f" * 64,
        adapter_key="ols_cross_sectional_regression",
        adapter_version="numpy_lstsq_v1",
        checkpoint=checkpoint,
        worker_key="worker-a",
        fencing_token=7,
    )

    assert persisted.staged == checkpoint
    with pytest.raises(TrainablePublicationError, match="lost its Graph Work lease"):
        persist_trainable_fold_checkpoint(
            engine,
            graph_work_item_id=work_id,
            member_ordinal=1,
            matrix_fingerprint="f" * 64,
            adapter_key="ols_cross_sectional_regression",
            adapter_version="numpy_lstsq_v1",
            checkpoint=checkpoint,
            worker_key="worker-a",
            fencing_token=6,
        )
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE workspace.v022_graph_work_item "
                "SET cancel_requested_at=now() WHERE graph_work_item_id=:work"
            ),
            {"work": work_id},
        )
    with pytest.raises(TrainablePublicationError, match="lost its Graph Work lease"):
        persist_trainable_fold_checkpoint(
            engine,
            graph_work_item_id=work_id,
            member_ordinal=2,
            matrix_fingerprint="f" * 64,
            adapter_key="ols_cross_sectional_regression",
            adapter_version="numpy_lstsq_v1",
            checkpoint=checkpoint,
            worker_key="worker-a",
            fencing_token=7,
        )
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM aggregation.v023_trainable_fold_checkpoint "
                    "WHERE graph_work_item_id=:work"
                ),
                {"work": work_id},
            )
            == 1
        )


def _payload(hash_character: str) -> StagedPartitionPayload:
    return StagedPartitionPayload(
        partition_key_hash="0" * 64,
        content_hash=hash_character * 64,
        storage_uri=f"payload-object://sha256/{hash_character * 64}.parquet",
        byte_size=10,
        row_count=1,
        file_extension="parquet",
        statistics={},
    )
