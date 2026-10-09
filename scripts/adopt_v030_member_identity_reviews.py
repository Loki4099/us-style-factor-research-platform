"""Adopt previously published, hash-bound identity reviews into runtime lineage."""

import json
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.member_identity_review import record_member_identity_review


def main():
    review = json.loads(
        Path("reports/v0.30/p1/membership-identity-review-20260930.json").read_bytes()
    )
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        with engine.connect() as c:
            universes = set(
                c.scalars(
                    text(
                        "SELECT universe_definition_id FROM data.membership_revision WHERE "
                        "disclosure_document->>'review_hash'=:hash"
                    ),
                    dict(hash=sha256_hexdigest(review)),
                )
            )
        if len(universes) != 1:
            raise ValueError("identity_review_not_bound_to_published_membership")
        universe = next(iter(universes))
        lake = DockerVolumeBlobStore()
        ids = [
            str(
                record_member_identity_review(
                    engine, lake, universe, r, reviewed_at=review["reviewed_at"]
                )
            )
            for r in review["reviews"]
        ]
        report = dict(
            adopted_artifacts=ids,
            universe=str(universe),
            membership_changed=False,
            source_report_hash=sha256_hexdigest(review),
        )
        Path("reports/v0.30/p1/member-identity-review-adoption.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print("adopted exact-event identity reviews", len(ids))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
