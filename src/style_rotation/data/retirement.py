"""Offline, verified retirement of superseded objects into the existing raw lake.

Receipts remain relational metadata. Archived payloads are never a normal-reader
fallback. Current heads, required historical prefixes and current projections
are protected; historical dates are not a retirement criterion.
"""

import hashlib
import json
from pathlib import Path

from sqlalchemy import text

from style_rotation.data.revision.contracts import load_dataset_revision_manifest


def confined(root, relative):
    root = root.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("retirement_path_outside_owned_root")
    return path


def protected_revisions(engine, root):
    from style_rotation.data.ready_market import key_for, preparation_references
    from style_rotation.data.unified import UnifiedAssetData

    with engine.connect() as c:
        protected = set(
            map(
                str,
                c.execute(
                    text("""WITH RECURSIVE history AS (
          SELECT listing_sid,dimension_key,dataset_revision_id FROM data.asset_dimension_head
          UNION
          SELECT l.listing_sid,l.dimension_key,l.parent_dataset_revision_id FROM history h
          JOIN data.asset_history_link l USING(listing_sid,dimension_key,dataset_revision_id)
          WHERE l.parent_dataset_revision_id IS NOT NULL
        ) SELECT dataset_revision_id FROM history
        UNION SELECT b.dataset_revision_id FROM data.asset_pool_head h
          JOIN data.asset_pool_release p USING(asset_pool_revision_id)
          JOIN data.asset_pool_data_binding b USING(data_binding_set_id)""")
                ).scalars(),
            )
        )
    assets = UnifiedAssetData(engine, root)
    for ref in preparation_references(assets):
        path = root / "ready-market/index" / (key_for(ref) + ".json")
        if path.is_file():
            protected.add(json.loads(path.read_bytes())["dataset_revision_id"])
    return protected


def inventory(engine, root):
    root = Path(root).resolve()
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("retirement_requires_candidate")
    protected = protected_revisions(engine, root)
    with engine.connect() as c:
        rows = list(
            c.execute(
                text(
                    "SELECT l.* FROM data.dataset_object_locator l "
                    "LEFT JOIN data.dataset_retirement r USING(dataset_revision_id) "
                    "WHERE r.dataset_revision_id IS NULL ORDER BY l.dataset_revision_id"
                )
            ).mappings()
        )
    result = []
    active_paths = set()
    for row in rows:
        manifest_path = confined(root, row["manifest_uri"])
        object_root = confined(root, row["object_root_uri"])
        if not manifest_path.is_file():
            if str(row["dataset_revision_id"]) in protected:
                raise ValueError("retirement_current_manifest_missing")
            raise ValueError(
                "retirement_unarchived_manifest_missing:" + str(row["dataset_revision_id"])
            )
        payload = manifest_path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != row["manifest_hash"]:
            raise ValueError("retirement_manifest_hash_mismatch")
        manifest = load_dataset_revision_manifest(manifest_path)
        files = [(manifest_path, row["manifest_hash"])] + [
            (confined(object_root, p.relative_object_path), p.payload_hash)
            for p in manifest.partitions
        ]
        if str(row["dataset_revision_id"]) in protected:
            active_paths.update(p for p, _ in files)
        else:
            result.append(dict(revision=str(row["dataset_revision_id"]), files=files))
    return protected, active_paths, result


def retire(engine, root, store, *, apply=False):
    root = Path(root).resolve()
    protected, active_paths, candidates = inventory(engine, root)
    summary = dict(
        protected_revisions=len(protected),
        candidates=len(candidates),
        retired=0,
        removed_files=0,
        applied=apply,
    )
    if not apply:
        return summary
    # API must be stopped; interrupted validation or live services are not a cleanup gate.
    with engine.connect() as lease:
        if not lease.scalar(text("SELECT pg_try_advisory_lock(250018525)")):
            raise ValueError("retirement_requires_stopped_client")
        try:
            if not lease.scalar(text("SELECT pg_try_advisory_lock(300029001)")):
                raise ValueError("retirement_requires_stopped_worker")
            with engine.connect() as c:
                if c.scalar(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM ops.pipeline_worker WHERE "
                        "heartbeat_at>now()-interval '120 seconds')"
                    )
                ):
                    raise ValueError("retirement_requires_stopped_worker")
            protected, active_paths, candidates = inventory(engine, root)
            summary.update(protected_revisions=len(protected), candidates=len(candidates))
            archived = {}
            # Resume interrupted cleanup only after re-verifying the durable receipt
            # and every archived blob. A local payload is never the only backup.
            with engine.connect() as c:
                prior = (
                    c.execute(
                        text(
                            "SELECT dataset_revision_id,archive_manifest_hash,receipt "
                            "FROM data.dataset_retirement"
                        )
                    )
                    .mappings()
                    .all()
                )
            for row in prior:
                if str(row["dataset_revision_id"]) in protected:
                    raise ValueError("retirement_current_revision_already_retired")
                raw = store.read(row["archive_manifest_hash"])
                if hashlib.sha256(raw).hexdigest() != row["archive_manifest_hash"]:
                    raise ValueError("retirement_receipt_readback_failed")
                if json.loads(raw) != row["receipt"]:
                    raise ValueError("retirement_receipt_differs")
                for entry in row["receipt"]["files"]:
                    path = confined(root, entry["path"])
                    if path.exists():
                        digest = entry["sha256"]
                        if hashlib.sha256(store.read(digest)).hexdigest() != digest:
                            raise ValueError("retirement_archive_readback_failed")
                        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                            raise ValueError("retirement_payload_hash_mismatch")
                        archived[path] = digest
            for item in candidates:
                receipts = []
                for path, digest in item["files"]:
                    if path not in archived:
                        payload = path.read_bytes()
                        if hashlib.sha256(payload).hexdigest() != digest:
                            raise ValueError("retirement_payload_hash_mismatch")
                        blob = store.put(payload)
                        if (
                            blob.content_hash != digest
                            or hashlib.sha256(store.read(digest)).hexdigest() != digest
                        ):
                            raise ValueError("retirement_archive_readback_failed")
                        archived[path] = digest
                    receipts.append(dict(path=path.relative_to(root).as_posix(), sha256=digest))
                receipt = dict(
                    schema="retired_dataset.v1",
                    dataset_revision_id=item["revision"],
                    files=receipts,
                    replay="explicit_isolated_restore_only",
                )
                blob = store.put(json.dumps(receipt, sort_keys=True).encode())
                if hashlib.sha256(store.read(blob.content_hash)).hexdigest() != blob.content_hash:
                    raise ValueError("retirement_receipt_readback_failed")
                with engine.begin() as c:
                    c.execute(
                        text(
                            "INSERT INTO data.dataset_retirement "
                            "(dataset_revision_id,archive_manifest_hash,archive_uri,receipt) "
                            "VALUES(:r,:h,:u,CAST(:doc AS jsonb)) ON CONFLICT DO NOTHING"
                        ),
                        dict(
                            r=item["revision"],
                            h=blob.content_hash,
                            u=store.uri(blob.content_hash),
                            doc=json.dumps(receipt),
                        ),
                    )
                summary["retired"] += 1
            # Only unshared, verified archived files are removed, each individually.
            for path in archived:
                if path not in active_paths:
                    checked = confined(root, path.relative_to(root))
                    checked.unlink()
                    summary["removed_files"] += 1
        finally:
            lease.execute(text("SELECT pg_advisory_unlock(300029001)"))
            lease.execute(text("SELECT pg_advisory_unlock(250018525)"))
    return summary


def _consolidate_history(engine, root):
    """Explicit migration of required prefixes; facts and coverage must not change."""
    from style_rotation.data.asset_adoption import market_coordinates_equal
    from style_rotation.data.market_correction import publish_correction
    from style_rotation.data.revision.reader import DatasetReadRequest
    from style_rotation.data.unified import UnifiedAssetData

    assets = UnifiedAssetData(engine, Path(root))
    assets._candidate()
    with engine.connect() as c:
        rows = list(
            c.execute(
                text(
                    "SELECT h.listing_sid,h.dataset_revision_id FROM data.asset_dimension_head h "
                    "JOIN data.asset_history_link l "
                    "USING(listing_sid,dimension_key,dataset_revision_id) "
                    "WHERE h.dimension_key='market_daily_bar' AND "
                    "l.parent_dataset_revision_id IS NOT NULL ORDER BY h.listing_sid"
                )
            ).all()
        )
    changed = 0
    for listing, old_id in rows:
        reference = assets.reference(listing, "market_daily_bar", revision_id=old_id)
        frame = assets.read(reference)
        with engine.connect() as c:
            source = dict(
                c.execute(
                    text("SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:r"),
                    dict(r=old_id),
                )
                .mappings()
                .one()
            )
        revision = publish_correction(
            assets,
            frame,
            reference,
            source,
            ["complete_required_history_consolidation"],
            policy="canonical_asset_history.v1",
        )
        with engine.connect() as c:
            fingerprint = c.scalar(
                text(
                    "SELECT revision_fingerprint FROM data.dataset_revision WHERE "
                    "dataset_revision_id=:r"
                ),
                dict(r=revision),
            )
        restored = assets.reader.read(
            dataset_revision_id=revision,
            revision_fingerprint=fingerprint,
            data_root=Path(root),
            request=DatasetReadRequest(),
        ).frame
        if len(frame) != len(restored) or not market_coordinates_equal(frame, restored):
            raise ValueError("consolidation_changed_market_facts")
        with engine.begin() as c:
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
                dict(k=f"asset:market_daily_bar:{listing}"),
            )
            current = c.scalar(
                text(
                    "SELECT dataset_revision_id FROM data.asset_dimension_head WHERE "
                    "listing_sid=:l AND dimension_key='market_daily_bar' FOR UPDATE"
                ),
                dict(l=listing),
            )
            if current != old_id:
                raise ValueError("consolidation_head_changed")
            c.execute(
                text(
                    "INSERT INTO "
                    "data.asset_history_link(listing_sid,dimension_key,dataset_revision_id)"
                    " VALUES(:l,'market_daily_bar',:r) ON CONFLICT DO NOTHING"
                ),
                dict(l=listing, r=revision),
            )
            c.execute(
                text(
                    "UPDATE data.asset_dimension_head SET "
                    "dataset_revision_id=:r,generation=generation+1,updated_at=now() "
                    "WHERE listing_sid=:l AND dimension_key='market_daily_bar'"
                ),
                dict(l=listing, r=revision),
            )
        changed += 1
    with engine.connect() as c:
        remaining = c.scalar(
            text(
                "SELECT count(*) FROM data.asset_dimension_head h "
                "JOIN data.asset_history_link l "
                "USING(listing_sid,dimension_key,dataset_revision_id) "
                "WHERE h.dimension_key='market_daily_bar' AND "
                "l.parent_dataset_revision_id IS NOT NULL"
            )
        )
    return dict(consolidated_assets=changed, history_parents_remaining=remaining)


def consolidate_history(engine, root):
    """Run the explicit history migration only while both runtime leases are idle."""
    with engine.connect() as lease:
        if not lease.scalar(text("SELECT pg_try_advisory_lock(250018525)")):
            raise ValueError("consolidation_requires_stopped_client")
        worker_lock = False
        try:
            worker_lock = bool(lease.scalar(text("SELECT pg_try_advisory_lock(300029001)")))
            if not worker_lock or lease.scalar(
                text(
                    "SELECT EXISTS(SELECT 1 FROM ops.pipeline_worker "
                    "WHERE heartbeat_at>now()-interval '120 seconds')"
                )
            ):
                raise ValueError("consolidation_requires_stopped_worker")
            return _consolidate_history(engine, root)
        finally:
            if worker_lock:
                lease.execute(text("SELECT pg_advisory_unlock(300029001)"))
            lease.execute(text("SELECT pg_advisory_unlock(250018525)"))
