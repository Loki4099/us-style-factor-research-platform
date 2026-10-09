import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration


def test_membership_events_are_raw_linked_immutable_and_replay_idempotent():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    config = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(config["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        with engine.connect() as connection, connection.begin():
            event_id = connection.scalar(
                text("SELECT event_id FROM data.membership_change_event LIMIT 1")
            )
            assert event_id is not None, "Run the candidate official evidence import first"
            missing = connection.scalar(
                text("""SELECT count(*) FROM data.membership_change_event e
                WHERE NOT EXISTS (SELECT 1 FROM data.source_snapshot_blob b
                 WHERE b.snapshot_id=e.snapshot_id AND b.content_hash=e.content_hash)""")
            )
            assert missing == 0
            count = connection.scalar(text("SELECT count(*) FROM data.membership_change_event"))
            connection.execute(
                text("""INSERT INTO data.membership_change_event
                SELECT * FROM data.membership_change_event WHERE event_id=:id
                ON CONFLICT DO NOTHING"""),
                dict(id=event_id),
            )
            assert (
                connection.scalar(text("SELECT count(*) FROM data.membership_change_event"))
                == count
            )
            with pytest.raises(DBAPIError, match="immutable"), connection.begin_nested():
                connection.execute(
                    text(
                        "UPDATE data.membership_change_event SET action='addition' "
                        "WHERE event_id=:id"
                    ),
                    dict(id=event_id),
                )
    finally:
        engine.dispose()
