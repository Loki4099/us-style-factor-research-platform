"""Trace evidence candidates for priced historical members lacking status. Read only."""

import json
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.status_review import review_member_status
from style_rotation.data.unified import UnifiedAssetData


def main():
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        review = review_member_status(engine, assets, pool)
        ids = [r["security_sid"] for r in review["gaps"] if r["has_direct_price_head"]]
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            roots = [
                dict(r)
                for r in c.execute(
                    text("""
                SELECT l.security_sid,l.listing_sid,r.dataset_revision_id,r.artifact_id
                FROM catalog.listing l JOIN data.asset_dimension_head h USING(listing_sid)
                JOIN data.dataset_revision r USING(dataset_revision_id)
                WHERE l.security_sid=ANY(CAST(:ids AS uuid[]))
                AND h.dimension_key='market_daily_bar' ORDER BY l.security_sid,l.listing_sid
            """),
                    dict(ids=ids),
                ).mappings()
            ]
            imports = [
                dict(r)
                for r in c.execute(
                    text("""
                WITH RECURSIVE edges(child,parent) AS (
                    SELECT artifact_id,depends_on_artifact_id FROM lineage.artifact_dependency
                    UNION
                    SELECT child.artifact_id,parent.artifact_id FROM data.dataset_revision child
                    JOIN data.dataset_revision parent
                        ON parent.dataset_revision_id=child.parent_revision_id
                    UNION
                    SELECT child.artifact_id,parent.artifact_id FROM data.dataset_revision_input i
                    JOIN data.dataset_revision child USING(dataset_revision_id)
                    JOIN data.dataset_revision parent ON parent.dataset_revision_id=i.input_id
                    WHERE i.input_kind='dataset_revision'
                    UNION
                    SELECT child.artifact_id,q.artifact_id FROM data.dataset_revision_input i
                    JOIN data.dataset_revision child USING(dataset_revision_id)
                    JOIN data.qualified_import_snapshot q ON q.import_snapshot_id=i.input_id
                    WHERE i.input_kind='qualified_import_snapshot'
                    UNION
                    SELECT child.artifact_id,q.artifact_id FROM data.dataset_revision_input i
                    JOIN data.dataset_revision child USING(dataset_revision_id)
                    JOIN data.source_snapshot q ON q.snapshot_id=i.input_id
                    WHERE i.input_kind='source_snapshot'
                    UNION
                    SELECT child.artifact_id,parent.artifact_id FROM data.asset_history_link h
                    JOIN data.dataset_revision child
                        ON child.dataset_revision_id=h.dataset_revision_id
                    JOIN data.dataset_revision parent
                        ON parent.dataset_revision_id=h.parent_dataset_revision_id
                ), ancestors(root,id) AS (
                    SELECT id,id FROM unnest(CAST(:roots AS uuid[])) roots(id)
                    UNION
                    SELECT a.root,e.parent FROM ancestors a JOIN edges e ON e.child=a.id
                ) SELECT DISTINCT a.root,q.import_snapshot_id,q.content_hash,q.object_uri,
                    q.source_system_key,q.source_release_key,q.knowledge_cutoff_at
                FROM ancestors a JOIN data.qualified_import_snapshot q ON q.artifact_id=a.id
                ORDER BY a.root,q.import_snapshot_id
            """),
                    dict(roots=sorted({r["artifact_id"] for r in roots}, key=str)),
                ).mappings()
            ]
            aliases = [
                dict(r)
                for r in c.execute(
                    text("""
                SELECT * FROM catalog.security_identity_resolution
                WHERE alias_security_sid=ANY(CAST(:ids AS uuid[]))
                   OR canonical_security_sid=ANY(CAST(:ids AS uuid[]))
                ORDER BY alias_security_sid,canonical_security_sid,effective_from
            """),
                    dict(ids=ids),
                ).mappings()
            ]
            lifecycle = [
                dict(r)
                for r in c.execute(
                    text("""
                SELECT * FROM catalog.security_lifecycle_event
                WHERE security_sid=ANY(CAST(:ids AS uuid[])) ORDER BY security_sid,effective_session
            """),
                    dict(ids=ids),
                ).mappings()
            ]
        report = dict(
            status_review_fingerprint=review["fingerprint"],
            identities=len(ids),
            price_roots=roots,
            linked_imports=imports,
            aliases=aliases,
            lifecycle=lifecycle,
            historical_price_links_traversed=True,
            typed_dataset_inputs_traversed=True,
            database_written=False,
            absence_of_links_does_not_prove_raw_files_absent=True,
        )
        Path("reports/v0.30/p1/missing-status-sources-expanded-20261001.json").write_text(
            json.dumps(report, default=str, indent=2) + "\n", encoding="utf-8"
        )
        print(
            json.dumps(
                dict(
                    identities=len(ids),
                    price_roots=len(roots),
                    linked_imports=len(imports),
                    aliases=len(aliases),
                    lifecycle=len(lifecycle),
                )
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
