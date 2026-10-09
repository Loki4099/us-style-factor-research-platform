"""Actual retained September 30 observation; all publication writes roll back."""

import json
import os
from contextlib import nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.current_membership import (
    CurrentSp500MembershipRepository,
    parse_current_sp500_evidence,
)
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore


def test_reviewed_distribution_publication_keeps_raw_dependency_and_parser_policy():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    hashes = (
        "2a34a088b4b46fc995065c400789983b90320ebe98836c782b3773a67d533540",
        "ed6d0ea5b8902d8ac04672a9a3f1960d8279b49e85861754d2f954414b8bcbf5",
        "856f861830118a84de66855dfefa27ac1fcad7c5a91685f5c56c04fe6bcdbeda",
    )
    lake = DockerVolumeBlobStore()
    evidence = parse_current_sp500_evidence(
        *(lake.read(h) for h in hashes),
        target_session=date(2026, 9, 30),
        knowledge_cutoff_at=datetime.now(UTC),
    )
    assert len(evidence.constituents) == 503
    try:
        with engine.connect() as c:
            transaction = c.begin()
            try:
                ids = [
                    c.scalar(
                        text(
                            "SELECT snapshot_id FROM data.source_snapshot WHERE content_hash=:h "
                            "ORDER BY fetched_at LIMIT 1"
                        ),
                        dict(h=h),
                    )
                    for h in hashes
                ]
                repo = CurrentSp500MembershipRepository(
                    SimpleNamespace(begin=lambda: nullcontext(c), connect=lambda: nullcontext(c))
                )
                publication = repo.publish(
                    evidence,
                    state_street_snapshot_id=ids[0],
                    nasdaq_listed_snapshot_id=ids[1],
                    other_listed_snapshot_id=ids[2],
                )
                repeated = repo.publish(
                    evidence,
                    state_street_snapshot_id=ids[0],
                    nasdaq_listed_snapshot_id=ids[1],
                    other_listed_snapshot_id=ids[2],
                )
                assert repeated.reused
                assert repeated.membership_revision_id == publication.membership_revision_id
                found = repo.find(date(2026, 9, 30), require_current_policy=True)
                assert found.membership_revision_id == publication.membership_revision_id
                assert found.membership_count == 503
                count = c.scalar(
                    text(
                        "SELECT count(*) FROM data.membership_revision m "
                        "JOIN lineage.artifact_dependency d USING(artifact_id) "
                        "WHERE m.membership_revision_id=:r "
                        "AND d.role='current_proxy_classification_source'"
                    ),
                    dict(r=publication.membership_revision_id),
                )
                assert count == 1
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
