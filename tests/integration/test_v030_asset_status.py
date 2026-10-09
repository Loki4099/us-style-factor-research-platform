"""Exercise candidate status publication SQL in an outer rollback transaction."""

import json
import os
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.asset_status import AssetStatusRepository
from style_rotation.data.production import PRODUCTION_LANES

pytestmark = pytest.mark.integration


def test_status_publication_is_pinned_idempotent_fenced_and_immutable():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        pool = AssetPoolService(engine).resolve(
            profile="production_current",
            activation_channel=PRODUCTION_LANES["us_stock_sp500"].activation_channel,
        )
        sid = UUID("b6f23285-49f8-5430-b324-38e6baf374fb")
        with engine.connect() as c:
            transaction = c.begin()
            try:

                class SandboxEngine:
                    url = engine.url

                    @contextmanager
                    def begin(self):
                        with c.begin_nested():
                            yield c

                    @contextmanager
                    def connect(self):
                        yield c

                repo = AssetStatusRepository(SandboxEngine())
                existing = c.scalar(
                    text(
                        "SELECT status_revision_id FROM data.asset_status_head "
                        "WHERE security_sid=:sid"
                    ),
                    dict(sid=sid),
                )
                # A distinct test source ensures the same assertions work after real adoption.
                fixture = replace(pool, asset_pool_revision_id=uuid4())
                first = repo.adopt_legacy(fixture, sid, expected_head=existing)
                assert first == repo.reference(sid)
                # Adoption preserves historical intervals instead of replacing them
                # with one current-day row.
                assert any(
                    i.effective_from <= pool.coverage_end
                    and (i.effective_to is None or pool.coverage_end < i.effective_to)
                    for i in first.intervals
                )
                if existing is not None:
                    assert repo.reference(sid, revision_id=existing).source_revision_id == existing
                assert repo.adopt_legacy(fixture, sid, expected_head=existing) == first
                next_source = replace(fixture, asset_pool_revision_id=uuid4())
                with pytest.raises(ValueError, match="head_changed"):
                    repo.adopt_legacy(next_source, sid, expected_head=uuid4())
                second = repo.adopt_legacy(next_source, sid, expected_head=first.source_revision_id)
                assert second.source_revision_id == first.source_revision_id
                assert repo.reference(sid, revision_id=first.source_revision_id) == first
                assert repo.reference(sid) == second
                observations = c.scalar(
                    text(
                        "SELECT count(*) FROM data.asset_status_observation "
                        "WHERE security_sid=:sid AND source_revision_id=ANY(CAST(:ids AS uuid[]))"
                    ),
                    dict(
                        sid=sid,
                        ids=[fixture.asset_pool_revision_id, next_source.asset_pool_revision_id],
                    ),
                )
                assert observations == 2

                with pytest.raises(DBAPIError, match="immutable"), c.begin_nested():
                    c.execute(
                        text(
                            "UPDATE data.asset_status_interval SET is_tradable=false "
                            "WHERE status_revision_id=:rid"
                        ),
                        dict(rid=first.source_revision_id),
                    )
                bad = replace(
                    next_source,
                    asset_pool_revision_id=uuid4(),
                    asset_states=tuple(
                        replace(s, is_tradable=False) if s.security_sid == sid else s
                        for s in pool.asset_states
                    ),
                )
                with pytest.raises(ValueError, match="source_conflict"):
                    repo.adopt_legacy(bad, sid, expected_head=second.source_revision_id)
                assert repo.reference(sid) == second
                # A real new reason publishes v3; the same raw observation then replays.
                material_pool = replace(
                    next_source,
                    asset_pool_revision_id=uuid4(),
                    asset_states=tuple(
                        replace(state, reason_codes=(*state.reason_codes, "test_material_review"))
                        if state.security_sid == sid
                        else state
                        for state in pool.asset_states
                    ),
                )
                third = repo.adopt_legacy(
                    material_pool, sid, expected_head=second.source_revision_id
                )
                assert third.source_revision_id != second.source_revision_id
                assert third == repo.reference(sid)
                assert (
                    repo.adopt_legacy(material_pool, sid, expected_head=third.source_revision_id)
                    == third
                )
                assert repo.reference(sid, revision_id=second.source_revision_id) == second
                with pytest.raises(DBAPIError), c.begin_nested():
                    other = next(s.security_sid for s in pool.asset_states if s.security_sid != sid)
                    c.execute(
                        text(
                            "INSERT INTO data.asset_status_head"
                            "(security_sid,status_revision_id,generation) "
                            "VALUES(:sid,:rid,1) ON CONFLICT(security_sid) DO UPDATE SET "
                            "status_revision_id=excluded.status_revision_id"
                        ),
                        dict(sid=other, rid=second.source_revision_id),
                    )
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
