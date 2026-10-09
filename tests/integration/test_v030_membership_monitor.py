"""Real candidate event constraints and raw provenance, entirely rolled back."""

import json
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.membership_monitor import persist_events

pytestmark = pytest.mark.integration


def test_monitor_event_replay_and_raw_hash_guard():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    engine = create_engine(
        json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"]
    )
    assert engine.url.database == "style_rotation_v030_candidate"
    lake = DockerVolumeBlobStore()
    try:
        with engine.connect() as c:
            tx = c.begin()
            try:
                row = (
                    c.execute(text("SELECT * FROM data.membership_change_event LIMIT 1"))
                    .mappings()
                    .one()
                )
                item = dict(
                    snapshot_id=row["snapshot_id"],
                    content_hash=row["content_hash"],
                    events=[
                        dict(
                            source_url=row["source_url"],
                            published_date=row["published_date"],
                            effective_date=row["effective_date"],
                            action=row["action"],
                            symbol=row["source_symbol"],
                            company=row["company_name"],
                        )
                    ],
                )
                transactional = SimpleNamespace(begin=lambda: nullcontext(c))
                persist_events(transactional, lake, row["universe_definition_id"], item)
                count = c.scalar(text("SELECT count(*) FROM data.membership_change_event"))
                persist_events(transactional, lake, row["universe_definition_id"], item)
                assert c.scalar(text("SELECT count(*) FROM data.membership_change_event")) == count
                with pytest.raises(ValueError, match="snapshot_hash_differs"):
                    persist_events(
                        transactional,
                        lake,
                        row["universe_definition_id"],
                        {**item, "content_hash": "0" * 64},
                    )
            finally:
                tx.rollback()
    finally:
        engine.dispose()
