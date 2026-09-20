"""Read-only v0.26 product/evidence identity audit across runtime activation."""

import argparse
import hashlib
import json
from pathlib import Path

from sqlalchemy import create_engine, text


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["before", "after"], required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    activation = json.loads((root / "deployment/active-runtime.json").read_bytes())
    database = activation["database_url"].rsplit("/", 1)[0] + "/style_rotation_v026_s6"
    engine = create_engine(database)
    import os

    if args.phase == "before":
        os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(
            root / "v0.26/contracts/contract_release.v0.26.0.json"
        )
    else:
        assert activation["database_url"] == database
    from style_rotation.config.candidate_gate import (
        historical_deployment,
        validate_candidate_database,
    )
    from style_rotation.config.runtime_release import runtime_contract_release

    release = runtime_contract_release()
    validate_candidate_database(
        engine,
        release,
        historical_deployment(root),
        expected_database="style_rotation_v026_s6",
    )
    tables = [
        "product_definition",
        "product_version",
        "research_evidence",
        "research_evidence_partition",
        "deployment",
        "recommendation_head",
        "recommendation",
        "recommendation_member",
    ]
    snapshots = {}
    with engine.connect() as c:
        c.execute(text("SET TRANSACTION READ ONLY"))
        for table in tables:
            rows = c.execute(text(f"SELECT row_to_json(t) FROM product.{table} t")).scalars()
            hashes = sorted(
                hashlib.sha256(
                    json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                for row in rows
            )
            snapshots[table] = {
                "count": len(hashes),
                "sha256": hashlib.sha256("\n".join(hashes).encode()).hexdigest(),
            }
        active = [
            dict(r)
            for r in c.execute(
                text("""SELECT p.product_key, v.product_version_id::text, v.version_number,
            v.contract_release_sha256, d.lifecycle_state,
            v.resolved_configuration ? 'framework_selection' AS framework
            FROM product.deployment d JOIN product.product_definition p USING(product_definition_id)
            JOIN product.product_version v ON v.product_version_id=d.deployed_product_version_id
            WHERE d.lifecycle_state='active' ORDER BY p.product_key""")
            ).mappings()
        ]
    assert len(active) == 15 and all(
        p["framework"] and p["contract_release_sha256"] == release.sha256 for p in active
    )
    report = {
        "release_sha256": release.sha256,
        "tables": snapshots,
        "active_products": active,
    }
    if args.phase == "after":
        before = json.loads((root / "reports/v0.26/s6-identities-before.json").read_bytes())
        assert before == report, "product_or_evidence_identity_changed_during_switch"
    target = root / f"reports/v0.26/s6-identities-{args.phase}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    engine.dispose()
    print(
        json.dumps(
            {
                "status": "passed",
                "phase": args.phase,
                "active_products": len(active),
                "tables": snapshots,
            }
        )
    )


if __name__ == "__main__":
    main()
