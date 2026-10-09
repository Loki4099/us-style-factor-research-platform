"""Reconcile the complete preserved import with the canonical timeline, read-only."""

import hashlib
import json
import os
import zipfile
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine

from style_rotation.data.membership_history import pin_membership
from style_rotation.data.unified import compare_membership


def main():
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    archive = (
        Path(os.environ["LOCALAPPDATA"])
        / "MigratoryBird/archive/exports/sp500_history_20260911.zip"
    )
    with zipfile.ZipFile(archive) as payload:
        prefix = "houniao_sp500_history_20260911/"
        raw = payload.read(prefix + "asset_pool.json")
        checks = json.loads(payload.read(prefix + "checksums.json"))
        digest = hashlib.sha256(raw).hexdigest()
        if digest != checks["asset_pool.json"]:
            raise ValueError("preserved_member_import_hash_differs")
        baseline = json.loads(raw)
    engine = create_engine(
        config["database_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    try:
        if engine.url.database != "style_rotation_v030_candidate":
            raise ValueError("candidate_required")
        member = pin_membership(engine, UUID(baseline["universe_definition_id"]))
        start = date.fromisoformat(baseline["coverage_start"])
        end = date.fromisoformat(baseline["coverage_end"])
        prior = [
            dict(
                security_sid=r["security_sid"],
                effective_from=date.fromisoformat(r["effective_from"]),
                effective_to=date.fromisoformat(r["effective_to"]) if r["effective_to"] else None,
            )
            for r in baseline["membership_intervals"]
        ]
        current = [asdict(i) for i in member.timeline(start=start, end=end)]
        differences = compare_membership(
            prior,
            current,
            start,
            end,
            identity_links=[asdict(i) for i in member.identities],
            known_at=member.knowledge_cutoff_at,
        )
        report = dict(
            checked_at=datetime.now(UTC),
            baseline_sha256=digest,
            baseline_revision=baseline["membership_revision_id"],
            canonical_revision=member.membership_revision_id,
            compared_start=start,
            compared_end=end,
            source_intervals=len(prior),
            differences=differences,
            imported_history_preserved=not differences,
            original_csv_independently_verified=False,
            disclosure=(
                "Preserved derived import reconciled; original CSV and every "
                "historical event are not independently certified."
            ),
            missing_data_policy=(
                "Keep members; qualify assets by dated data/status evidence; "
                "disclose excluded eligibility and restrict unresolved "
                "held-position results."
            ),
        )
        output = root / "reports/v0.30/p1/member-baseline-reconciliation.json"
        output.write_text(
            json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                dict(
                    imported_history_preserved=not differences,
                    difference_segments=len(differences),
                    through=str(end),
                )
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
